"""Аварийное отключение 2FA пользователя.

Зачем: если администратор потерял телефон и резервные коды, войти он
уже не сможет, а снять защиту через API нельзя без действующего кода.
Доступ к серверу (shell, docker exec) — последний рубеж, и команда даёт
им штатный способ, не заставляя править таблицы SQL вручную.

Запуск:

    python manage.py reset_2fa admin
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from accounts.models import AuditLog, TwoFactor


class Command(BaseCommand):
    help = 'Отключает двухфакторную аутентификацию пользователя.'

    def add_arguments(self, parser):
        parser.add_argument('username', help='Логин пользователя.')

    def handle(self, *args, **options):
        User = get_user_model()
        username = options['username'].strip()
        user = User.objects.filter(username__iexact=username).first()
        if user is None:
            raise CommandError(f'пользователь {username} не найден')

        device = TwoFactor.objects.filter(user=user).first()
        if device is None:
            self.stdout.write(f'у пользователя {user.username} 2FA не настроена')
            return
        device.delete()
        # Действие меняет защиту аккаунта, поэтому остаётся в журнале.
        AuditLog.objects.create(
            action='2fa.reset',
            actor=None,
            project=None,
            block_id=user.username[:64],
        )
        self.stdout.write(self.style.SUCCESS(
            f'2FA пользователя {user.username} отключена',
        ))
