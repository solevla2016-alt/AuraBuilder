"""Двухфакторная аутентификация по TOTP (ТЗ п.7.7.3).

Второй фактор — шестизначный код из приложения-аутентификатора
(Яндекс Ключ, Google Authenticator и совместимые). Почему TOTP, а не
SMS: код не зависит от сотового оператора и зарубежного шлюза, работает
офлайн и ничего не стоит платформе; приложение-аутентификатор есть у
каждого сотрудника.

Порядок входа:

1. Логин и пароль проверяются как обычно.
2. Если 2FA включена — вместо токенов сервер отдаёт короткоживущий
   подписанный `challenge` (5 минут) и ждёт код на `/api/auth/login/2fa/`.
   Пароль сам по себе токенов не даёт.
3. Код TOTP принимается один раз: запоминается номер шага, и тот же
   (или более ранний) шаг повторно не проходит. Резервный код гасится
   условным UPDATE, поэтому два одновременных запроса не могут оба
   использовать один код.

Суперпользователям (администраторам платформы) в облаке 2FA
обязательна: без неё вход отдаёт `twoFactorSetupRequired` и challenge,
по которому можно только начать настройку, — это не полный доступ.
В self-hosted и разработке `REQUIRE_2FA_FOR_STAFF` по умолчанию
выключен, чтобы установщик не остался без входа после `createsuperuser`.

Challenge подписан Django signing и привязан к хэшу пароля: смена
пароля или отзыв SECRET_KEY делают старые challenge недействительными.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from urllib.parse import quote

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from secretstore.crypto import SecretsUnavailable, SecretUnreadable

from . import totp
from .email_status import EMAIL_NOT_VERIFIED_DETAIL, email_verified
from .models import TwoFactor, TwoFactorRecoveryCode
from .permissions import IsAuthenticatedUser
from .sessions import issue_login_tokens
from .tokens import hash_token

logger = logging.getLogger(__name__)

User = get_user_model()

#: Назначения challenge: полный вход после пароля и первичная настройка
#: обязательного 2FA для администратора. Разные назначения не дают
#: использовать challenge настройки для входа по коду.
PURPOSE_LOGIN = 'login'
PURPOSE_SETUP = 'setup'

_CHALLENGE_SALT = 'accounts.two_factor.challenge'

#: Алфавит резервных кодов без похожих друг на друга символов (0/O,
#: 1/I/L): коды переписывают с экрана на бумагу или вводят руками.
_RECOVERY_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
_RECOVERY_COUNT = 10
_RECOVERY_LENGTH = 10


# --- Модель и правила ---------------------------------------------------

def two_factor_required(user) -> bool:
    """Обязательна ли 2FA для этого пользователя.

    Требование ТЗ п.7.7.3 относится к администраторам платформы. Для
    остальных 2FA доступна добровольно: включённая защита действует
    всегда, независимо от роли.
    """
    if not getattr(settings, 'REQUIRE_2FA_FOR_STAFF', False):
        return False
    return bool(user and (user.is_staff or user.is_superuser))


def confirmed_device(user):
    """Подключённый и подтверждённый второй фактор либо None."""
    if not user or not getattr(user, 'is_authenticated', False):
        return None
    return TwoFactor.objects.filter(
        user=user, confirmed_at__isnull=False,
    ).first()


def two_factor_enabled(user) -> bool:
    return confirmed_device(user) is not None


# --- Challenge ----------------------------------------------------------

def _fingerprint(user) -> str:
    return user.get_session_auth_hash()[:16]


def make_challenge(user, purpose: str) -> str:
    """Подписанный пропуск на второй шаг входа."""
    return signing.dumps(
        {
            'uid': user.pk,
            'ph': _fingerprint(user),
            'purpose': purpose,
        },
        salt=_CHALLENGE_SALT,
        compress=True,
    )


def read_challenge(token, purpose: str):
    """Пользователь из challenge либо None.

    Проверяются подпись, срок, назначение, активность и привязка к
    текущему паролю: после смены пароля старый challenge не проходит.
    """
    if not token:
        return None
    max_age = int(getattr(settings, 'TWO_FACTOR_CHALLENGE_MAX_AGE', 300))
    try:
        data = signing.loads(token, salt=_CHALLENGE_SALT, max_age=max_age)
    except signing.BadSignature:
        return None
    if not isinstance(data, dict) or data.get('purpose') != purpose:
        return None
    user = User.objects.filter(pk=data.get('uid'), is_active=True).first()
    if user is None:
        return None
    if not hmac.compare_digest(str(data.get('ph', '')), _fingerprint(user)):
        return None
    return user


# --- Секрет, TOTP и резервные коды -------------------------------------

def otpauth_uri(user, secret: str) -> str:
    """Ссылка otpauth:// для приложения-аутентификатора."""
    label = quote(f'AuraBuilder:{user.username}', safe='')
    issuer = quote('AuraBuilder', safe='')
    return (
        f'otpauth://totp/{label}?secret={secret}&issuer={issuer}'
        f'&algorithm=SHA1&digits={totp.DIGITS}&period={totp.PERIOD_SECONDS}'
    )


def _new_recovery_code() -> str:
    raw = ''.join(
        secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_LENGTH)
    )
    return f'{raw[:5]}-{raw[5:]}'


def normalize_recovery_code(code: str) -> str:
    """Резервный код без дефиса и пробелов, в верхнем регистре."""
    return ''.join(
        ch for ch in (code or '').upper() if ch.isalnum()
    )


def _consume_totp(device: TwoFactor, code: str) -> bool:
    """Проверяет TOTP и запоминает шаг. Исключения шифрования — наружу."""
    counter = totp.matching_counter(
        device.get_secret(), code,
    )
    if counter is None:
        return False
    # Условный UPDATE: если параллельный запрос уже принял этот же или
    # более поздний шаг, второй остаётся без входа. Так один код нельзя
    # применить дважды даже при гонке.
    updated = TwoFactor.objects.filter(
        pk=device.pk,
        confirmed_at__isnull=False,
        last_used_counter__lt=counter,
    ).update(last_used_counter=counter)
    return updated == 1


def _consume_recovery_code(device: TwoFactor, code: str) -> bool:
    normalized = normalize_recovery_code(code)
    if len(normalized) != _RECOVERY_LENGTH:
        return False
    code_hash = hash_token(normalized)
    with transaction.atomic():
        row = TwoFactorRecoveryCode.objects.filter(
            device=device, code_hash=code_hash, used_at__isnull=True,
        ).first()
        if row is None:
            return False
        updated = TwoFactorRecoveryCode.objects.filter(
            pk=row.pk, used_at__isnull=True,
        ).update(used_at=timezone.now())
        return updated == 1


def verify_second_factor(device: TwoFactor, code: str, request=None) -> str | None:
    """Проверяет TOTP или резервный код.

    Возвращает вид принятого кода (`totp` / `recovery`) либо None.
    Использование резервного кода пишется в журнал: это событие значит,
    что человек мог потерять телефон или что код достался чужому.
    """
    if _consume_totp(device, code):
        return 'totp'
    if _consume_recovery_code(device, code):
        if request is not None:
            from .serializers import audit_account

            audit_account('2fa.recovery_code.used', device.user, request)
        return 'recovery'
    return None


# --- Сериализаторы ------------------------------------------------------

class CodeSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=64, trim_whitespace=True)


class ChallengeSerializer(serializers.Serializer):
    challenge = serializers.CharField(max_length=512)


class ChallengeCodeSerializer(serializers.Serializer):
    challenge = serializers.CharField(max_length=512)
    code = serializers.CharField(max_length=64, trim_whitespace=True)


class DisableSerializer(serializers.Serializer):
    password = serializers.CharField(write_only=True, trim_whitespace=False)
    code = serializers.CharField(max_length=64, trim_whitespace=True)


# --- Общие ответы -------------------------------------------------------

def _challenge_refused() -> Response:
    return Response(
        {
            'detail': 'Сессия входа истекла. Войдите снова.',
            'code': 'two_factor_challenge_invalid',
        },
        status=status.HTTP_400_BAD_REQUEST,
    )


def _unavailable() -> Response:
    # Ключа шифрования нет или он не подходит: без него проверить код
    # нельзя. Честный 503 лучше, чем «неверный код», который заставил бы
    # человека искать проблему в приложении-аутентификаторе.
    return Response(
        {
            'detail': 'Двухфакторная аутентификация временно недоступна. '
                      'Попробуйте позже или обратитесь к администратору.',
        },
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


def _resolve_actor(request, data, allow_challenge: bool = True):
    """Кто выполняет действие: вошедший пользователь или challenge настройки.

    Возвращает (user, via_challenge, response_с_ошибкой).
    """
    if request.user and request.user.is_authenticated:
        return request.user, False, None
    if not allow_challenge:
        return None, False, Response(
            {'detail': 'Требуется вход в систему.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    raw = data.get('challenge') if isinstance(data, dict) else None
    if not raw:
        return None, False, Response(
            {'detail': 'Требуется вход в систему.'},
            status=status.HTTP_401_UNAUTHORIZED,
        )
    user = read_challenge(raw, PURPOSE_SETUP)
    if user is None or two_factor_enabled(user):
        return None, True, _challenge_refused()
    return user, True, None


# --- Представления ------------------------------------------------------

class SetupTwoFactorView(APIView):
    """Начинает подключение 2FA: выдаёт ключ и otpauth-ссылку.

    Работает и из настроек уже вошедшего человека, и по challenge
    администратора, которому 2FA обязательна. Прежний неподтверждённый
    ключ заменяется: человек мог перезагрузить страницу и начать заново.
    Подтверждённый второй фактор повторно не перезаписывается — для
    смены устройства его нужно сначала отключить кодом.
    """

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    def post(self, request):
        actor, _, error = _resolve_actor(request, request.data)
        if error is not None:
            return error
        if TwoFactor.objects.filter(
            user=actor, confirmed_at__isnull=False,
        ).exists():
            return Response(
                {
                    'detail': 'Двухфакторная аутентификация уже включена.',
                    'code': 'two_factor_already_enabled',
                },
                status=status.HTTP_409_CONFLICT,
            )

        secret = totp.generate_secret()
        with transaction.atomic():
            device = TwoFactor.objects.select_for_update().filter(
                user=actor,
            ).first()
            if device is None:
                device = TwoFactor(user=actor)
            device.confirmed_at = None
            device.last_used_counter = -1
            try:
                device.set_secret(secret)
            except SecretsUnavailable as e:
                logger.error(
                    '2FA %s: нет ключа шифрования (%s)', actor.username, e,
                )
                return _unavailable()
            device.save()
            device.recovery_codes.all().delete()

        return Response({
            'secret': secret,
            'otpauthUri': otpauth_uri(actor, secret),
        })


class EnableTwoFactorView(APIView):
    """Включает 2FA после проверки первого кода.

    Резервные коды возвращаются один раз в открытом виде: в базе
    остаются только их хэши, восстановить показанные коды нельзя.
    По challenge администратора успешное включение сразу завершает вход
    и отдаёт токены — иначе ему пришлось бы вводить код ещё раз на
    экране входа.
    """

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    def post(self, request):
        actor, via_challenge, error = _resolve_actor(request, request.data)
        if error is not None:
            return error
        serializer = CodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        code = serializer.validated_data['code']

        with transaction.atomic():
            device = TwoFactor.objects.select_for_update().filter(
                user=actor,
            ).first()
            if device is None or device.confirmed_at is not None:
                return Response(
                    {'detail': 'Подключение 2FA не ожидает подтверждения.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            try:
                counter = totp.matching_counter(device.get_secret(), code)
            except (SecretsUnavailable, SecretUnreadable) as e:
                logger.error(
                    '2FA %s: секрет недоступен (%s)', actor.username, e,
                )
                return _unavailable()
            if counter is None or counter <= device.last_used_counter:
                return Response(
                    {'detail': 'Неверный код.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            now = timezone.now()
            codes = [_new_recovery_code() for _ in range(_RECOVERY_COUNT)]
            TwoFactorRecoveryCode.objects.filter(device=device).delete()
            TwoFactorRecoveryCode.objects.bulk_create([
                TwoFactorRecoveryCode(
                    device=device,
                    code_hash=hash_token(normalize_recovery_code(value)),
                    created_at=now,
                )
                for value in codes
            ])
            device.confirmed_at = now
            # Включение по challenge — это уже полный вход: код погашен.
            # При включении из настроек тем же кодом человек может войти
            # в течение текущих 30 секунд, поэтому шаг ещё не считается
            # использованным для входа; повторное применение погасит уже
            # сам вход.
            device.last_used_counter = counter if via_challenge else counter - 1
            device.save(update_fields=['confirmed_at', 'last_used_counter'])

        from .serializers import audit_account

        audit_account('2fa.enabled', actor, request)
        payload = {
            'detail': 'Двухфакторная аутентификация включена.',
            'recoveryCodes': codes,
        }
        if via_challenge:
            payload.update(issue_login_tokens(actor))
        return Response(payload)


class DisableTwoFactorView(APIView):
    """Отключает 2FA по паролю и действующему коду.

    Одного пароля мало: если он украден, 2FA как раз и должна помешать
    снять защиту. Принимается TOTP или резервный код — телефон может
    быть уже потерян.
    """

    permission_classes = [IsAuthenticatedUser]
    throttle_scope = 'login'

    def post(self, request):
        serializer = DisableSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if not request.user.check_password(
            serializer.validated_data['password'],
        ):
            return Response(
                {'detail': 'Пароль не совпадает.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        device = TwoFactor.objects.filter(
            user=request.user, confirmed_at__isnull=False,
        ).first()
        if device is None:
            return Response(
                {'detail': 'Двухфакторная аутентификация не включена.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            verified = verify_second_factor(
                device, serializer.validated_data['code'], request,
            )
        except (SecretsUnavailable, SecretUnreadable) as e:
            logger.error(
                '2FA %s: секрет недоступен (%s)', request.user.username, e,
            )
            return _unavailable()
        if not verified:
            return Response(
                {'detail': 'Неверный код.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        device.delete()
        from .serializers import audit_account

        audit_account('2fa.disabled', request.user, request)
        return Response({
            'detail': 'Двухфакторная аутентификация отключена.',
        })


class TwoFactorStatusView(APIView):
    """Состояние 2FA для экрана безопасности."""

    permission_classes = [IsAuthenticatedUser]

    def get(self, request):
        device = TwoFactor.objects.filter(
            user=request.user, confirmed_at__isnull=False,
        ).first()
        return Response({
            'enabled': device is not None,
            'required': two_factor_required(request.user),
            'recoveryCodesLeft': (
                device.recovery_codes.filter(used_at__isnull=True).count()
                if device is not None else 0
            ),
        })


class LoginTwoFactorView(APIView):
    """Второй шаг входа: код по challenge, выданному после пароля."""

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    def post(self, request):
        serializer = ChallengeCodeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = read_challenge(
            serializer.validated_data['challenge'], PURPOSE_LOGIN,
        )
        if user is None:
            return _challenge_refused()
        # Проверка повторяется на втором шаге: за пять минут действие
        # challenge адрес могли перестать считать подтверждённым.
        if not email_verified(user):
            return Response(
                {
                    'detail': EMAIL_NOT_VERIFIED_DETAIL,
                    'code': 'email_not_verified',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        device = TwoFactor.objects.filter(
            user=user, confirmed_at__isnull=False,
        ).first()
        if device is None:
            # 2FA отключили между шагами — challenge больше не к чему
            # применить, начинаем вход заново.
            return _challenge_refused()
        try:
            verified = verify_second_factor(
                device, serializer.validated_data['code'], request,
            )
        except (SecretsUnavailable, SecretUnreadable) as e:
            logger.error('2FA %s: секрет недоступен (%s)', user.username, e)
            return _unavailable()
        if not verified:
            return Response(
                {'detail': 'Неверный код.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(issue_login_tokens(user))


__all__ = [
    'DisableTwoFactorView',
    'EnableTwoFactorView',
    'LoginTwoFactorView',
    'PURPOSE_LOGIN',
    'PURPOSE_SETUP',
    'SetupTwoFactorView',
    'TwoFactorStatusView',
    'confirmed_device',
    'make_challenge',
    'normalize_recovery_code',
    'otpauth_uri',
    'read_challenge',
    'two_factor_enabled',
    'two_factor_required',
    'verify_second_factor',
]
