"""Подтверждение email при регистрации (ТЗ п.9.3, п.7.6.6).

Проверяются свойства, от которых зависит доверие к адресу:

* до подтверждения вход не выдаёт токенов, хотя пароль верный;
* ключ из письма хранится только хэшем, живёт сутки и срабатывает один
  раз;
* повторное письмо гасит прежний ключ, но только если новое дошло;
* ответ на повторную отправку не выдаёт, есть ли такой аккаунт;
* при выключенной проверке (разработка, self-hosted) поведение прежнее:
  регистрация сразу даёт вход.
"""

from __future__ import annotations

import hashlib

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.email_status import email_verified
from accounts.emails import DeliveryResult
from accounts.models import AuditLog, EmailConfirmation

User = get_user_model()

REGISTER_URL = '/api/auth/register/'
LOGIN_URL = '/api/auth/login/'
CONFIRM_URL = '/api/auth/confirm-email/'
RESEND_URL = '/api/auth/confirm-email/resend/'
RESET_REQUEST_URL = '/api/auth/password-reset/request/'
RESET_CONFIRM_URL = '/api/auth/password-reset/confirm/'

REGISTER_PAYLOAD = {
    'username': 'newcomer',
    'email': 'newcomer@example.com',
    'password': 'Auraduilder-2026-Newcomer',
    'consent_pdn': True,
}


def key_from_mail() -> str:
    """Ключ из последнего письма.

    Читаем список писем в момент вызова: значение по умолчанию
    вычислилось бы при импорте модуля, когда тестовый outbox ещё пуст.
    """
    body = mail.outbox[-1].body
    start = body.index('token=') + len('token=')
    end = body.find('\n', start)
    if end == -1:
        end = len(body)
    return body[start:end].strip()


@override_settings(
    LOGIN_ATTEMPT_LIMIT=1000,
    REQUIRE_EMAIL_VERIFICATION=True,
    # Здесь проверяется подтверждение адреса, а не 2FA: администратор
    # платформы в этом классе входит без второго фактора.
    REQUIRE_2FA_FOR_STAFF=False,
    PLATFORM_BASE_URL='https://aura.example',
)
class EmailVerificationTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.client = APIClient()

    def register(self, **overrides):
        payload = dict(REGISTER_PAYLOAD, **overrides)
        return self.client.post(REGISTER_URL, payload, format='json')

    def test_registration_sends_link_and_marks_verification_needed(self):
        response = self.register()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(response.json()['emailVerificationRequired'])
        self.assertEqual(
            response.json()['user']['email'], 'newcomer@example.com',
        )
        self.assertEqual(len(mail.outbox), 1)
        letter = mail.outbox[0]
        self.assertEqual(letter.to, ['newcomer@example.com'])
        self.assertIn('подтвержд', letter.subject.lower())
        self.assertIn('https://aura.example/confirm-email/?token=', letter.body)
        self.assertIn('24 часа', letter.body)
        # Неподтверждённый адрес — не блокировка: администратор
        # отключает аккаунт отдельно, и подтверждение не должно снимать
        # чужую блокировку.
        self.assertTrue(User.objects.get(username='newcomer').is_active)

    def test_key_is_not_stored_in_clear(self):
        self.register()
        key = key_from_mail()
        stored = EmailConfirmation.objects.get()

        self.assertNotEqual(stored.key_hash, key)
        self.assertEqual(
            stored.key_hash,
            hashlib.sha256(key.encode('utf-8')).hexdigest(),
        )

    def test_link_lives_24_hours(self):
        self.register()
        stored = EmailConfirmation.objects.get()
        delta = stored.expires_at - stored.created_at

        self.assertGreaterEqual(delta, timezone.timedelta(hours=23, minutes=59))
        self.assertLessEqual(delta, timezone.timedelta(hours=24, minutes=1))

    def test_login_before_confirmation_gives_no_tokens(self):
        self.register()

        response = self.client.post(
            LOGIN_URL,
            {'login': 'newcomer', 'password': REGISTER_PAYLOAD['password']},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()['code'], 'email_not_verified')
        self.assertIn('не подтверждён', response.json()['detail'])
        self.assertNotIn('access', response.json())

    def test_confirmation_returns_tokens_and_allows_login(self):
        self.register()
        key = key_from_mail()

        response = self.client.post(CONFIRM_URL, {'token': key}, format='json')

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('access', response.json())
        self.assertIn('refresh', response.json())
        self.assertEqual(response.json()['user']['username'], 'newcomer')
        self.assertTrue(
            EmailConfirmation.objects.filter(confirmed_at__isnull=False).exists()
        )
        self.assertIn(
            'email.confirmed',
            AuditLog.objects.values_list('action', flat=True),
        )

        login = self.client.post(
            LOGIN_URL,
            {'login': 'newcomer', 'password': REGISTER_PAYLOAD['password']},
            format='json',
        )
        self.assertEqual(login.status_code, 200, login.data)
        self.assertIn('access', login.json())

    def test_key_is_single_use(self):
        self.register()
        key = key_from_mail()

        self.assertEqual(
            self.client.post(CONFIRM_URL, {'token': key}, format='json').status_code,
            200,
        )
        second = self.client.post(CONFIRM_URL, {'token': key}, format='json')

        self.assertEqual(second.status_code, 400)
        self.assertIn('уже использована', second.json()['detail'])
        self.assertNotIn('access', second.json())

    def test_wrong_key_is_refused(self):
        response = self.client.post(
            CONFIRM_URL, {'token': 'подделка'}, format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('недействительна', response.json()['detail'])

    def test_expired_key_is_refused(self):
        self.register()
        EmailConfirmation.objects.update(
            expires_at=timezone.now() - timezone.timedelta(minutes=1),
        )

        response = self.client.post(
            CONFIRM_URL, {'token': key_from_mail()}, format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('истёк', response.json()['detail'])
        self.assertFalse(email_verified(User.objects.get(username='newcomer')))

    def test_link_stops_working_after_email_change(self):
        self.register()
        User.objects.filter(username='newcomer').update(
            email='another@example.com',
        )

        response = self.client.post(
            CONFIRM_URL, {'token': key_from_mail()}, format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('недействительна', response.json()['detail'])

    def test_disabled_account_cannot_be_confirmed(self):
        self.register()
        User.objects.filter(username='newcomer').update(is_active=False)

        response = self.client.post(
            CONFIRM_URL, {'token': key_from_mail()}, format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('отключена', response.json()['detail'])
        self.assertNotIn(
            'access',
            self.client.post(
                CONFIRM_URL, {'token': key_from_mail()}, format='json',
            ).json(),
        )

    def test_resend_revokes_previous_key(self):
        self.register()
        old_key = key_from_mail()

        response = self.client.post(
            RESEND_URL, {'email': 'newcomer@example.com'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 2)
        new_key = key_from_mail()
        self.assertNotEqual(old_key, new_key)

        old = self.client.post(CONFIRM_URL, {'token': old_key}, format='json')
        self.assertEqual(old.status_code, 400)
        self.assertIn('устарела', old.json()['detail'])

        fresh = self.client.post(CONFIRM_URL, {'token': new_key}, format='json')
        self.assertEqual(fresh.status_code, 200)

    def test_resend_answer_hides_whether_email_exists(self):
        known = self.client.post(
            RESEND_URL, {'email': 'nobody@example.com'}, format='json',
        )
        self.register()
        mail.outbox.clear()
        existing = self.client.post(
            RESEND_URL, {'email': 'newcomer@example.com'}, format='json',
        )

        self.assertEqual(known.status_code, 200)
        self.assertEqual(known.json(), existing.json())
        self.assertEqual(len(mail.outbox), 1)

    def test_resend_for_unknown_email_sends_nothing(self):
        response = self.client.post(
            RESEND_URL, {'email': 'nobody@example.com'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_resend_for_inactive_user_sends_nothing(self):
        self.register()
        User.objects.filter(username='newcomer').update(is_active=False)
        mail.outbox.clear()

        response = self.client.post(
            RESEND_URL, {'email': 'newcomer@example.com'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_resend_is_audited(self):
        self.register()
        AuditLog.objects.all().delete()

        self.client.post(
            RESEND_URL, {'email': 'newcomer@example.com'}, format='json',
        )

        self.assertIn(
            'email.confirmation.sent',
            AuditLog.objects.values_list('action', flat=True),
        )

    def test_resend_for_confirmed_user_sends_nothing(self):
        self.register()
        self.client.post(CONFIRM_URL, {'token': key_from_mail()}, format='json')
        mail.outbox.clear()

        response = self.client.post(
            RESEND_URL, {'email': 'newcomer@example.com'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_email_on_resend_is_400(self):
        response = self.client.post(
            RESEND_URL, {'email': 'не-адрес'}, format='json',
        )
        self.assertEqual(response.status_code, 400)

    def test_failed_resend_does_not_kill_previous_key(self):
        self.register()
        old_key = key_from_mail()

        from unittest.mock import patch

        failed = DeliveryResult(False, 'primary', 'SMTP недоступен')
        with patch('accounts.verification.send_mail', return_value=failed):
            response = self.client.post(
                RESEND_URL, {'email': 'newcomer@example.com'},
                format='json',
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(
            EmailConfirmation.objects.filter(
                confirmed_at__isnull=True, invalidated_at__isnull=True,
            ).exists()
        )
        confirmed = self.client.post(
            CONFIRM_URL, {'token': old_key}, format='json',
        )
        self.assertEqual(confirmed.status_code, 200, confirmed.data)

    def test_failed_registration_letter_does_not_break_signup(self):
        from unittest.mock import patch

        failed = DeliveryResult(False, 'primary', 'SMTP недоступен')
        with patch('accounts.verification.send_mail', return_value=failed):
            response = self.register()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(User.objects.filter(username='newcomer').exists())
        self.assertEqual(len(mail.outbox), 0)
        self.assertFalse(email_verified(User.objects.get(username='newcomer')))

    def test_superuser_is_not_locked_out(self):
        User.objects.create_superuser(
            'admin', 'admin@example.com', REGISTER_PAYLOAD['password'],
        )

        response = self.client.post(
            LOGIN_URL,
            {'login': 'admin', 'password': REGISTER_PAYLOAD['password']},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('access', response.json())

    def test_password_reset_link_confirms_email(self):
        user = User.objects.create_user(
            'newcomer', 'newcomer@example.com', REGISTER_PAYLOAD['password'],
        )
        self.assertFalse(email_verified(user))

        self.client.post(
            RESET_REQUEST_URL, {'email': 'newcomer@example.com'}, format='json',
        )
        key = key_from_mail()
        response = self.client.post(
            RESET_CONFIRM_URL,
            {'token': key, 'password': 'Another-secret-2026'},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('access', response.json())
        user.refresh_from_db()
        self.assertTrue(email_verified(user))
        login = self.client.post(
            LOGIN_URL,
            {'login': 'newcomer', 'password': 'Another-secret-2026'},
            format='json',
        )
        self.assertEqual(login.status_code, 200, login.data)

    def test_registration_audit_records_sent_confirmation(self):
        self.register()
        self.assertIn(
            'email.confirmation.sent',
            AuditLog.objects.values_list('action', flat=True),
        )


@override_settings(LOGIN_ATTEMPT_LIMIT=1000, REQUIRE_EMAIL_VERIFICATION=False)
class EmailVerificationDisabledTests(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()
        self.client = APIClient()

    def test_registration_logs_in_immediately_without_letter(self):
        response = self.client.post(REGISTER_URL, REGISTER_PAYLOAD, format='json')

        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(response.json()['emailVerificationRequired'])
        self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(EmailConfirmation.objects.count(), 0)
        login = self.client.post(
            LOGIN_URL,
            {
                'login': REGISTER_PAYLOAD['username'],
                'password': REGISTER_PAYLOAD['password'],
            },
            format='json',
        )
        self.assertEqual(login.status_code, 200, login.data)
        self.assertIn('access', login.json())

    def test_resend_does_not_send_letter(self):
        User.objects.create_user(
            'newcomer', 'newcomer@example.com', REGISTER_PAYLOAD['password'],
        )

        response = self.client.post(
            RESEND_URL, {'email': 'newcomer@example.com'}, format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(mail.outbox), 0)
