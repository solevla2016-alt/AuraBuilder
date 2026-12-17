"""TOTP для второго фактора входа (ТЗ п.7.7.3).

Почему свой код, а не библиотека: алгоритм из RFC 6238 занимает два
десятка строк поверх стандартных hmac и hashlib, а любая сторонняя
зависимость — это ещё одна лицензия, обновление и риск в офлайн-поставке.
Проверяется реализация тестовыми векторами RFC, а не только собственными
сгенерированными кодами.

Параметры фиксированы (SHA-1, 6 цифр, шаг 30 секунд): их понимает любое
приложение-аутентификатор, включая Яндекс Ключ. Допуск ±1 шаг нужен из-за
расхождения часов у телефона и сервера; защита от повтора кода хранится
не здесь, а в модели — по последнему использованному шагу.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct

from django.utils import timezone

#: Длина шага и число цифр — стандарт RFC 6238 / Google Authenticator.
PERIOD_SECONDS = 30
DIGITS = 6

#: Допуск расхождения часов: один шаг назад и вперёд.
WINDOW = 1

#: 160 бит — рекомендуемая длина ключа для SHA-1.
SECRET_BYTES = 20


def generate_secret() -> str:
    """Новый ключ в base32 без выравнивающих «=»: так его вводят руками."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode(
        'ascii',
    ).rstrip('=')


def _decode_secret(secret: str) -> bytes:
    cleaned = ''.join((secret or '').split()).upper()
    if not cleaned:
        raise ValueError('пустой ключ TOTP')
    try:
        return base64.b32decode(cleaned + '=' * (-len(cleaned) % 8), casefold=True)
    except (ValueError, binascii.Error) as e:
        raise ValueError('некорректный ключ TOTP') from e


def now_timestamp() -> float:
    """Текущее время в секундах.

    Вынесено функцией, чтобы тесты могли зафиксировать часы и не
    зависеть от секунды, на которой запустился прогон.
    """
    return timezone.now().timestamp()


def code_at(secret: str, counter: int, digits: int = DIGITS) -> str:
    """Код для конкретного шага времени."""
    key = _decode_secret(secret)
    digest = hmac.new(key, struct.pack('>Q', counter), hashlib.sha1).digest()
    # Динамическое усечение из RFC 4226: смещение берётся из последнего
    # байта, старший бит отбрасывается, чтобы число было положительным.
    offset = digest[-1] & 0x0F
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def matching_counter(
    secret: str,
    code: str,
    *,
    at: float | None = None,
    window: int = WINDOW,
) -> int | None:
    """Шаг времени, которому соответствует код, либо None.

    Возвращает именно номер шага, а не просто «да/нет»: по нему
    вызывающий код отличает повтор того же кода от нового.
    Сравнение постоянного времени, чтобы по задержке нельзя было
    подбирать цифры посимвольно.
    """
    value = (code or '').strip().replace(' ', '')
    if len(value) != DIGITS or not value.isdigit():
        return None
    timestamp = now_timestamp() if at is None else at
    current = int(timestamp // PERIOD_SECONDS)
    for counter in range(current - window, current + window + 1):
        if counter < 0:
            continue
        if hmac.compare_digest(code_at(secret, counter), value):
            return counter
    return None


__all__ = [
    'DIGITS',
    'PERIOD_SECONDS',
    'SECRET_BYTES',
    'WINDOW',
    'code_at',
    'generate_secret',
    'matching_counter',
    'now_timestamp',
]
