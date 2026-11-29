"""Адрес вебхука: проверка и подключение без SSRF.

Вебхук — это запрос от имени платформы на адрес, который задаёт
пользователь. Без проверки адреса он превращается в SSRF: через него
можно достучаться до метаданных облака (169.254.169.254), до самого
Django на 127.0.0.1:8000 или до внутренних сервисов сети, закрытых
снаружи.

Проверяется не только строка URL, но и адреса, в которые разрешается
имя: DNS может указать на 127.0.0.1. Проверка повторяется в момент
отправки, а соединение идёт по уже проверенному IP — иначе между
проверкой и подключением имя можно переразрешить (DNS rebinding).
Редиректы не выполняются: иначе публичный адрес перенаправил бы запрос
на внутренний.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
from urllib.parse import quote, urlsplit

from django.conf import settings

#: Общее сообщение для адресов, ведущих внутрь. Конкретный диапазон не
#: называем: он ничего не даёт человеку, настраивающему приёмник, а
#: перечисление подсетей помогает тому, кто ищет обход.
BLOCKED = (
    'Адрес ведёт во внутреннюю сеть. Приёмник вебхука должен быть '
    'доступен из интернета.'
)

DEFAULT_PORTS = {'http': 80, 'https': 443}


class AddressError(ValueError):
    """Адрес нельзя использовать. Текст показывается в интерфейсе."""


def _allowed(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Адрес пригоден для исходящего запроса."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        # ::ffff:127.0.0.1 — это тот же 127.0.0.1 в другой записи.
        address = address.ipv4_mapped

    # Служебные адреса не разрешаются никогда, даже с исключением для
    # внутренней сети: именно на 169.254.169.254 живут метаданные
    # облака, и легального приёмника вебхуков там не бывает.
    if (
        address.is_link_local
        or address.is_multicast
        or address.is_unspecified
        or address.is_reserved
    ):
        return False

    if address.is_loopback or address.is_private:
        # Осознанное исключение для установок, где приёмники живут во
        # внутренней сети. По умолчанию выключено: иначе любой участник
        # проекта мог бы через вебхук ходить по внутренним сервисам.
        return bool(getattr(settings, 'WEBHOOK_ALLOW_PRIVATE_NETWORKS', False))

    return address.is_global


def resolve(host: str, port: int) -> list[tuple[int, tuple]]:
    """Разрешает имя и отбрасывает адреса не из публичного интернета.

    Проверяются все адреса имени: если хоть один ведёт внутрь, имя
    отвергается. Иначе достаточно было бы добавить к домену вторую
    A-запись, чтобы пройти проверку по первому адресу и попасть внутрь
    по второму.
    """

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise AddressError(f'Не удалось разрешить имя {host}.') from None

    addresses = []
    for family, _type, _proto, _canon, sockaddr in infos:
        # У link-local IPv6 в адресе бывает зона (fe80::1%eth0), а
        # ipaddress её не принимает. Сама зона проверку не меняет.
        raw = str(sockaddr[0]).split('%', 1)[0]
        address = ipaddress.ip_address(raw)
        if not _allowed(address):
            raise AddressError(BLOCKED)
        addresses.append((family, sockaddr))

    if not addresses:
        raise AddressError(f'У имени {host} нет адресов.')
    return addresses


def check_url(url: str) -> str:
    """Проверяет адрес и возвращает его без изменений.

    Вызывается при сохранении вебхука, чтобы человек сразу увидел
    ошибку, а не узнал о ней из журнала доставок после публикации.
    """

    try:
        parsed = urlsplit(url)
    except ValueError:
        raise AddressError('Некорректный адрес.') from None

    # Только http(s): file:// и ftp:// означали бы, что «вебхук» читает
    # файлы или ходит по чужим протоколам от имени платформы.
    if parsed.scheme not in DEFAULT_PORTS:
        raise AddressError(
            'Адрес должен начинаться с http:// или https://.',
        )
    host = parsed.hostname
    if not host:
        raise AddressError('В адресе нет имени сервера.')
    if parsed.username is not None or parsed.password is not None:
        # Логин в адресе — ещё и способ замаскировать настоящее имя:
        # http://example.com@127.0.0.1/ выглядит как example.com.
        raise AddressError('Адрес не должен содержать логин и пароль.')

    try:
        port = parsed.port or DEFAULT_PORTS[parsed.scheme]
    except ValueError:
        raise AddressError('В адресе неверный порт.') from None

    resolve(host, port)
    return url


def _connect(
    addresses: list[tuple[int, tuple]], timeout: float,
) -> socket.socket:
    """Подключается к первому доступному адресу из проверенных."""

    last_error: OSError | None = None
    for family, sockaddr in addresses:
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    raise last_error or OSError('нет доступных адресов')


def post(
    url: str, body: bytes, headers: dict, timeout: float,
) -> tuple[int | None, str]:
    """POST на проверенный адрес. Возвращает код ответа и текст ошибки.

    Соединение идёт по IP из resolve(), а имя остаётся в заголовке Host и
    в проверке сертификата. Так DNS-rebinding между проверкой и
    подключением не срабатывает. Редиректы не выполняются: 3xx — это
    ответ приёмника, а не приглашение сходить по другому адресу.
    """

    try:
        parsed = urlsplit(url)
        port = parsed.port or DEFAULT_PORTS.get(parsed.scheme, 0)
    except ValueError:
        raise AddressError('Некорректный адрес вебхука.') from None

    scheme = parsed.scheme
    host = parsed.hostname
    if scheme not in DEFAULT_PORTS or not host:
        raise AddressError('Некорректный адрес вебхука.')

    # Повторная проверка в момент отправки: с сохранения адрес мог
    # измениться в DNS.
    addresses = resolve(host, port)

    path = parsed.path or '/'
    if parsed.query:
        path = f'{path}?{parsed.query}'
    # http.client отправляет только ASCII. Не-ASCII путь и пробелы
    # процент-кодируются; существующие %XX не трогаются (% в safe).
    path = quote(path, safe="/%:@!$&'()*+,;=-._~?")

    sock = None
    try:
        sock = _connect(addresses, timeout)
        if scheme == 'https':
            sock = ssl.create_default_context().wrap_socket(
                sock, server_hostname=host,
            )
            connection = http.client.HTTPSConnection(
                host, port, timeout=timeout,
            )
        else:
            connection = http.client.HTTPConnection(
                host, port, timeout=timeout,
            )
        # Сокет уже соединён с проверенным адресом. request() не станет
        # открывать своё соединение, если self.sock задан.
        connection.sock = sock
        connection.request('POST', path, body=body, headers=headers)
        response = connection.getresponse()
        if 200 <= response.status < 300:
            return response.status, ''
        if 300 <= response.status < 400:
            return response.status, (
                f'HTTP {response.status}: приёмник ответил редиректом; '
                'вебхуки не ходят по редиректам'
            )[:300]
        return response.status, f'HTTP {response.status}: {response.reason}'[:300]
    except (OSError, http.client.HTTPException) as exc:
        return None, f'нет связи: {exc}'[:300]
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


__all__ = [
    'AddressError',
    'check_url',
    'post',
    'resolve',
]
