"""Подтверждение email при регистрации (ТЗ п.9.3).

Регистрация создаёт пользователя сразу, но вход выдаёт токены только
после того, как человек перешёл по ссылке из письма. Так адрес
принадлежит тому, кто его указал, а не тому, кто первым ввёл чужую
почту в форму.

Почему не `is_active=False`: «неактивен» уже означает «отключён
администратором». Один флаг на два разных состояния не дал бы отличить
неподтверждённый адрес от заблокированного аккаунта и позволил бы
подтверждением снять чужую блокировку. Поэтому пользователь остаётся
активным, а вход проверяет подтверждение отдельно.

Ключ живёт в письме и в базе только хэшем. Ссылка ведёт на страницу
платформы (`/confirm-email/?token=…`), а не прямо в API: почтовые
сканеры и превью открывают ссылки сами, и одноразовый ключ сгорел бы
до того, как человек его нажал.
"""

from __future__ import annotations

import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.tokens import RefreshToken

from .email_status import email_verification_required, email_verified
from .emails import confirm_email_body, send_mail
from .models import EmailConfirmation
from .serializers import UserSerializer, audit_account
from .tokens import hash_token
from .two_factor import two_factor_enabled

logger = logging.getLogger(__name__)

User = get_user_model()

def _confirm_link(key: str) -> str:
    base = (getattr(settings, 'PLATFORM_BASE_URL', '') or '').rstrip('/')
    return f'{base}/confirm-email/?token={key}'


def issue_confirmation(user, request=None) -> bool:
    """Создаёт новый ключ, отправляет письмо и гасит прежние ключи.

    Прежние ключи гасятся только после успешной отправки: иначе сбой
    почты при повторном запросе убивал бы и то письмо, которое дошло
    в прошлый раз. Погашенные записи не удаляются, а помечаются — по
    ним видно, сколько раз адрес пытались подтвердить.
    """
    now = timezone.now()
    key = secrets.token_urlsafe(32)
    confirmation = EmailConfirmation.objects.create(
        user=user,
        email=user.email,
        key_hash=hash_token(key),
        expires_at=now + timedelta(
            hours=EmailConfirmation.TTL_HOURS,
        ),
    )

    result = send_mail(
        'AuraBuilder: подтверждение email',
        confirm_email_body(
            _confirm_link(key), EmailConfirmation.TTL_HOURS,
        ),
        [user.email],
    )
    if not result:
        # Не бросаем исключение наружу: регистрация уже состоялась, и
        # человек должен увидеть «проверьте почту», а не 500. Причину
        # пишем в журнал, письмо можно запросить повторно. Адрес в
        # аккаунте остаётся прежним, поэтому прежние ключи не трогаем.
        confirmation.invalidated_at = now
        confirmation.save(update_fields=['invalidated_at'])
        logger.error(
            'подтверждение email %s: письмо не отправлено (%s)',
            user.email, result.error,
        )
        return False

    EmailConfirmation.objects.filter(
        user=user,
        confirmed_at__isnull=True,
        invalidated_at__isnull=True,
    ).exclude(pk=confirmation.pk).update(invalidated_at=now)
    if request is not None:
        audit_account('email.confirmation.sent', user, request)
    return True


def mark_email_verified(user, *, proof: str = '') -> None:
    """Отмечает текущий адрес подтверждённым без одноразового ключа.

    Нужно для смены пароля по письму: ссылка восстановления уходит на
    тот же адрес и доказывает доступ к нему не хуже ссылки из
    подтверждения. Без этого человек, открывший письмо восстановления
    раньше письма регистрации, получил бы токены, но не смог бы войти
    после их истечения.
    """
    now = timezone.now()
    key_hash = hash_token(proof or secrets.token_urlsafe(32))
    # Повторный вызов не должен падать на уникальности key_hash.
    EmailConfirmation.objects.get_or_create(
        key_hash=key_hash,
        defaults={
            'user': user,
            'email': user.email,
            'expires_at': now,
            'confirmed_at': now,
        },
    )
    EmailConfirmation.objects.filter(
        user=user,
        confirmed_at__isnull=True,
        invalidated_at__isnull=True,
    ).update(invalidated_at=now)


class ConfirmEmailSerializer(serializers.Serializer):
    token = serializers.CharField(max_length=128)


class EmailOnlySerializer(serializers.Serializer):
    email = serializers.EmailField()


class ConfirmEmailView(APIView):
    """Подтверждает адрес по ключу из письма и сразу выдаёт токены.

    Токены здесь, а не отдельный вход после: ключ одноразовый, а человек
    только что доказал доступ к почте. Повторный ввод пароля ничего бы
    не проверил и только заставил бы его гадать, куда делся пароль.
    """

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    def post(self, request):
        serializer = ConfirmEmailSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        confirmation = EmailConfirmation.objects.filter(
            key_hash=hash_token(serializer.validated_data['token']),
        ).select_related('user').first()
        if confirmation is None or (
            confirmation.user.email.lower() != confirmation.email.lower()
        ):
            # Адрес в аккаунте уже другой — ссылка подтверждала бы не тот
            # адрес, который сейчас у пользователя.
            return Response(
                {'detail': 'Ссылка недействительна.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if confirmation.confirmed_at is not None:
            return Response(
                {'detail': 'Ссылка уже использована.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if confirmation.invalidated_at is not None:
            return Response(
                {'detail': 'Ссылка устарела: запрошена новая.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if confirmation.expired:
            return Response(
                {'detail': 'Срок действия ссылки истёк.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user = confirmation.user
        if not user.is_active:
            return Response(
                {'detail': 'Учётная запись отключена.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        now = timezone.now()
        # Условное обновление: два одновременных перехода по одной ссылке
        # не должны оба выдать токены. Побеждает тот, кто первым сменил
        # confirmed_at с NULL, второй получает «уже использована».
        updated = EmailConfirmation.objects.filter(
            pk=confirmation.pk,
            confirmed_at__isnull=True,
            invalidated_at__isnull=True,
        ).update(confirmed_at=now)
        if updated != 1:
            return Response(
                {'detail': 'Ссылка уже использована.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Остальные письма для того же адреса больше не нужны.
        EmailConfirmation.objects.filter(
            user=user, confirmed_at__isnull=True,
            invalidated_at__isnull=True,
        ).exclude(pk=confirmation.pk).update(invalidated_at=now)
        audit_account('email.confirmed', user, request)

        if two_factor_enabled(user):
            # У аккаунта уже есть второй фактор — переход по письму не
            # должен его обходить. Токены выдаст обычный вход с кодом.
            return Response({
                'detail': 'Email подтверждён. Войдите с паролем и кодом '
                          'из приложения-аутентификатора.',
                'twoFactorRequired': True,
            })

        refresh = RefreshToken.for_user(user)
        return Response({
            'detail': 'Email подтверждён.',
            'access': str(refresh.access_token),
            'refresh': str(refresh),
            'user': UserSerializer(user).data,
        })


class ResendConfirmationView(APIView):
    """Повторное письмо с подтверждением.

    Ответ одинаков для существующего и неизвестного адреса: иначе форма
    повторной отправки превращалась бы в проверку, зарегистрирован ли
    человек. Письмо уходит только активному и ещё не подтверждённому
    пользователю: подтверждённому оно не нужно, а заблокированному —
    тем более.
    """

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    ANSWER = {
        'detail': (
            'Если такой адрес зарегистрирован и ещё не подтверждён, '
            'письмо со ссылкой уже отправлено.'
        ),
    }

    def post(self, request):
        serializer = EmailOnlySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email'].lower()

        user = User.objects.filter(email__iexact=email).first()
        if (
            user is not None
            and user.is_active
            and email_verification_required()
            and not email_verified(user)
        ):
            issue_confirmation(user, request)
        return Response(self.ANSWER)


__all__ = [
    'ConfirmEmailView',
    'ResendConfirmationView',
    'issue_confirmation',
    'mark_email_verified',
]
