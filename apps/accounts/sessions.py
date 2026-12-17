"""Выдача пары JWT после полного входа (ТЗ п.7.7).

Вынесено в отдельный модуль, чтобы одинаково выдавать токены и при
обычном входе, и после второго фактора. Любой новый путь, который
решает «пустить пользователя», должен идти через эту функцию: иначе на
нём легко забыть двухфакторную проверку.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from .serializers import UserSerializer


def issue_login_tokens(user) -> dict:
    """Обновляет время входа и возвращает access, refresh и профиль."""
    # Время последнего входа пишется только после полного входа: пока
    # второй фактор не подтверждён, человек ещё не вошёл.
    user.last_login = timezone.now()
    user.save(update_fields=['last_login'])
    refresh = RefreshToken.for_user(user)
    return {
        'access': str(refresh.access_token),
        'refresh': str(refresh),
        'user': UserSerializer(user).data,
    }


__all__ = ['issue_login_tokens']
