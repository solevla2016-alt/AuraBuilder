"""Состояние подтверждения email — один ответ для входа и регистрации.

Вынесено из `verification.py` отдельным модулем, чтобы сериализатор
входа не тянул за собой представления и письма: иначе получился бы
циклический импорт, а правило «можно ли пускать» разъехалось бы по
нескольким местам.
"""

from __future__ import annotations

from django.conf import settings

from .models import EmailConfirmation

#: Текст отказа для неподтверждённого адреса. Один на вход по паролю и
#: на второй шаг 2FA: человек должен видеть одну и ту же подсказку, а
#: клиент — отличать этот случай по коду `email_not_verified`.
EMAIL_NOT_VERIFIED_DETAIL = (
    'Email не подтверждён. Перейдите по ссылке из письма или запросите '
    'письмо повторно.'
)


def email_verification_required() -> bool:
    """Требуется ли подтверждение адреса при входе."""
    return bool(getattr(settings, 'REQUIRE_EMAIL_VERIFICATION', False))


def email_verified(user) -> bool:
    """Подтверждён ли текущий адрес пользователя.

    Смотрим на адрес, а не только на пользователя: если человек сменит
    почту, прежнее подтверждение относилось к другой почте.

    Суперпользователь создаётся командой, а не регистрацией: подтверждать
    ему нечего, иначе включение проверки заперло бы администратора снаружи
    собственной установки.

    При выключенной проверке считаем адрес подтверждённым: иначе экран
    входа спрашивал бы то, что сервер всё равно не проверяет.
    """
    if not user.is_active:
        return False
    if not email_verification_required():
        return True
    if user.is_superuser:
        return True
    return EmailConfirmation.objects.filter(
        user=user,
        email__iexact=user.email,
        confirmed_at__isnull=False,
    ).exists()
