"""Учётные записи, роли в проекте и журнал действий.

Матрица ролей — ТЗ п.11.1:

* Owner — полный доступ, биллинг, удаление, управление ПДн;
* Admin — настройки, публикация, интеграции;
* Editor — контент, тексты, картинки;
* Dev — API, вебхуки, кастомный код;
* Viewer — только просмотр черновика.

Роль хранится не в проекте, а в связке «пользователь — проект»:
у одного человека разные права в разных проектах, а у проекта
несколько участников. Единственное исключение — Owner: у проекта он
всегда один, и хранить его надо в самом проекте, иначе проект останется
без владельца, то есть без того, кто может его удалить.
"""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from secretstore.services import SecretMixin


class Role(models.TextChoices):
    """Роли из ТЗ п.11.1. Значения хранятся в базе как строки."""

    OWNER = 'owner', 'Владелец'
    ADMIN = 'admin', 'Администратор'
    EDITOR = 'editor', 'Редактор'
    DEV = 'dev', 'Разработчик'
    VIEWER = 'viewer', 'Наблюдатель'


class Membership(models.Model):
    """Участие пользователя в проекте с правом по роли."""

    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    role = models.CharField(max_length=16, choices=Role.choices)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [
            # Один пользователь — одна роль в проекте. Без этого
            # два участника могли бы получить Viewer и Owner одновременно,
            # и проверка прав зависела бы от порядка строк в базе.
            models.UniqueConstraint(
                fields=['project', 'user'],
                name='unique_membership_per_project',
            ),
        ]
        ordering = ['user_id']

    def __str__(self) -> str:
        return f'{self.user_id} в {self.project_id}: {self.role}'


class AuditLog(models.Model):
    """Журнал действий (ТЗ п.11.2).

    Хранится год: в проекте без входа пользователя к персональным данным
    нельзя доказать, кто их читал. Поэтому запись создаётся на сервере
    при каждом изменении проекта, а не по желанию клиента.
    """

    # Действия хранятся строкой, а не ссылкой на справочник: перечень
    # расширяется вместе с этапами, и миграция на каждый новый тип
    # действия стоила бы дороже, чем строка в журнале.
    action = models.CharField(max_length=40)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_entries',
    )
    # Проект в журнале необязателен: вход, смена пароля и удаление
    # аккаунта случаются вне проекта, а журнал обязан их видеть.
    # SET_NULL, а не CASCADE: удаление проекта не должно стирать
    # историю обращений к данным, пока жива учётная запись.
    project = models.ForeignKey(
        'projects.Project',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_entries',
    )
    # Идентификатор изменённого объекта внутри дерева: дерево — это JSON,
    # и ссылка на конкретный блок в нём нужна журналу, а не БД.
    block_id = models.CharField(max_length=64, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['project', '-created_at'])]

    def __str__(self) -> str:
        return f'{self.created_at:%Y-%m-%d %H:%M} {self.action} ({self.actor_id})'


class UserConsent(models.Model):
    """Согласие на обработку персональных данных (ТЗ п.7.3, 152-ФЗ).

    Требуется логировать само согласие и возможность его отозвать, поэтому
    запись хранит не только факт, но и дату, версию документа и отзыв.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='consents',
    )
    # Версия текста согласия: смена формулировок не должна стирать
    # предыдущие записи, иначе нельзя доказать, на каких условиях
    # человек соглашался.
    document_version = models.CharField(max_length=20, default='1.0')
    granted_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ['-granted_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'document_version'],
                name='unique_consent_per_version',
            ),
        ]

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    def __str__(self) -> str:
        return f'согласие v{self.document_version}: {self.active}'


class PasswordReset(models.Model):
    """Запрос на восстановление пароля.

    Хранится не сам ключ, а его хэш: копия базы не должна позволять
    войти под пользователем. Собственный ключ живёт только в письме,
    а в таблице — его SHA-256.

    Срок и одноразовость проверяются по полям, а не по факту
    использования: истёкший ключ должен переставать работать даже
    тогда, когда никто не попытался его применить.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='password_resets',
    )
    key_hash = models.CharField(max_length=64, db_index=True, unique=True)
    requested_ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    #: Сколько живёт ссылка из письма.
    TTL_MINUTES = 60

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        return f'Восстановление пароля: {self.user} ({self.created_at:%d.%m %H:%M})'

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def usable(self) -> bool:
        """Ключ ещё можно применить."""
        return self.used_at is None and not self.expired


class EmailConfirmation(models.Model):
    """Подтверждение адреса электронной почты (ТЗ п.9.3).

    Ключ из письма, как и в восстановлении пароля, хранится только
    хэшем: копия базы не должна позволять подтвердить чужой адрес.
    Подтверждение отдельной таблицей, а не полем пользователя: стандартная
    модель Django — чужая таблица, а менять её ради одного флага значило
    бы вести собственную модель пользователя и переписывать все ссылки.

    `email` хранится рядом с ключом: если человек сменит адрес, старая
    ссылка подтверждала бы уже не тот адрес и должна перестать работать.
    `confirmed_at` и `invalidated_at` разделены намеренно: погашенный
    повторной отправкой ключ — не подтверждение адреса.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='email_confirmations',
    )
    email = models.EmailField()
    key_hash = models.CharField(max_length=64, db_index=True, unique=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    invalidated_at = models.DateTimeField(null=True, blank=True)

    #: Сколько живёт ссылка (ТЗ п.7.6.6): сутки. Дольше, чем у
    #: восстановления пароля: письмо с подтверждением часто открывают на
    #: следующий день, а цена ошибки здесь — повторная отправка.
    TTL_HOURS = 24

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'email'])]

    def __str__(self) -> str:
        return f'Подтверждение {self.email} ({self.created_at:%d.%m %H:%M})'

    @property
    def expired(self) -> bool:
        return timezone.now() >= self.expires_at

    @property
    def usable(self) -> bool:
        """Ключ ещё можно применить."""
        return (
            self.confirmed_at is None
            and self.invalidated_at is None
            and not self.expired
        )


class TwoFactor(SecretMixin, models.Model):
    """Подключённый второй фактор входа (ТЗ п.7.7.3).

    Ключ TOTP — такой же секрет, как пароль от хостинга: по нему
    генерируются коды входа, поэтому в базе он лежит зашифрованным
    кольцом `DJANGO_SECRET_ENCRYPTION_KEYS` (`SecretMixin`).

    `confirmed_at` отделяет начатую настройку от включённой: ключ,
    который человек ещё не проверил кодом, не должен требовать второй
    фактор при входе — иначе потеря страницы настройки заперла бы его
    снаружи. `last_used_counter` — номер последнего принятого шага
    TOTP: без него один и тот же код можно было бы применить повторно
    в течение 30 секунд (а с допуском часов — до полутора минут).
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='two_factor',
    )
    #: Идентификатор для контекста шифрования: он известен до сохранения,
    #: поэтому шифротекст нельзя перенести в запись другого пользователя.
    secret_token = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    secret_encrypted = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    last_used_counter = models.BigIntegerField(default=-1)

    class Meta:
        ordering = ['-created_at']

    def __str__(self) -> str:
        state = 'включён' if self.confirmed_at else 'не подтверждён'
        return f'2FA пользователя {self.user_id}: {state}'

    @property
    def confirmed(self) -> bool:
        return self.confirmed_at is not None


class TwoFactorRecoveryCode(models.Model):
    """Резервный код на случай потери приложения-аутентификатора.

    Хранится только SHA-256, как ключи из писем: копия базы не должна
    давать кодов входа. Код одноразовый — использованный помечается, а
    не удаляется, чтобы по журналу было видно, сколько осталось.
    """

    device = models.ForeignKey(
        TwoFactor,
        on_delete=models.CASCADE,
        related_name='recovery_codes',
    )
    code_hash = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['id']

    def __str__(self) -> str:
        return f'Резервный код 2FA пользователя {self.device.user_id}'
