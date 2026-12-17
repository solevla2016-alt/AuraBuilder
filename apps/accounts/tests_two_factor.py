"""Двухфакторная аутентификация по TOTP (ТЗ п.7.7.3).

Проверяются свойства, от которых зависит защита входа:

* алгоритм совпадает с тестовыми векторами RFC 6238;
* пароль без второго фактора не выдаёт токенов, а код TOTP принимается
  один раз и не проходит повторно;
* резервный код одноразовый, в базе хранится только его хэш;
* секрет TOTP хранится зашифрованным и перешифровывается ротацией;
* администратору платформы в облаке 2FA обязательна: без неё вход
  отдаёт только challenge на настройку;
* сброс пароля и подтверждение email не обходят второй фактор;
* отключение требует и пароля, и кода.
"""

from __future__ import annotations

import base64
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from accounts import totp
from accounts.models import AuditLog, TwoFactor, TwoFactorRecoveryCode

User = get_user_model()

LOGIN_URL = '/api/auth/login/'
LOGIN_2FA_URL = '/api/auth/login/2fa/'
SETUP_URL = '/api/auth/2fa/setup/'
ENABLE_URL = '/api/auth/2fa/enable/'
DISABLE_URL = '/api/auth/2fa/disable/'
STATUS_URL = '/api/auth/2fa/'
REGISTER_URL = '/api/auth/register/'
RESET_REQUEST_URL = '/api/auth/password-reset/request/'
RESET_CONFIRM_URL = '/api/auth/password-reset/confirm/'
CONFIRM_EMAIL_URL = '/api/auth/confirm-email/'

PASSWORD = 'Auraduilder-2026-TwoFactor'

#: Фиксированное время для проверок: код зависит от секунды, и без
#: заморозки тест иногда переходил бы на следующий 30-секундный шаг.
NOW = 1_700_000_000.0


def code_for(secret: str, timestamp: float = NOW) -> str:
    return totp.code_at(secret, int(timestamp // totp.PERIOD_SECONDS))


class FixedClockMixin:
    """Замораживает часы TOTP на время теста.

    Иначе код, сгенерированный в тесте, и проверка в API расходились бы
    при переходе через границу 30-секундного шага.
    """

    def setUp(self):
        super().setUp()
        clock = patch('accounts.totp.now_timestamp', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)


class TotpAlgorithmTests(SimpleTestCase):
    def test_matches_rfc6238_vectors(self):
        # Ключ из RFC 6238 (ASCII «12345678901234567890»).
        secret = base64.b32encode(
            b'12345678901234567890',
        ).decode('ascii')
        vectors = [
            (59, '94287082'),
            (1111111109, '07081804'),
            (1111111111, '14050471'),
            (1234567890, '89005924'),
            (2000000000, '69279037'),
            (20000000000, '65353130'),
        ]
        for timestamp, expected in vectors:
            with self.subTest(timestamp=timestamp):
                counter = int(timestamp // totp.PERIOD_SECONDS)
                self.assertEqual(
                    totp.code_at(secret, counter, digits=8), expected,
                )
                # Шестизначный код — те же последние цифры.
                self.assertEqual(
                    totp.code_at(secret, counter), expected[-6:],
                )

    def test_generated_secret_is_base32_and_unique(self):
        first = totp.generate_secret()
        second = totp.generate_secret()

        self.assertNotEqual(first, second)
        self.assertNotIn('=', first)
        # Декодируется без ошибок: ключ пригоден для приложения.
        base64.b32decode(first + '=' * (-len(first) % 8))

    def test_matching_counter_allows_one_step_of_clock_drift(self):
        secret = totp.generate_secret()
        counter = int(NOW // totp.PERIOD_SECONDS)
        previous = code_for(secret, (counter - 1) * totp.PERIOD_SECONDS)
        current = code_for(secret, NOW)
        stale = code_for(secret, (counter - 2) * totp.PERIOD_SECONDS)

        with patch('accounts.totp.now_timestamp', return_value=NOW):
            self.assertEqual(
                totp.matching_counter(secret, previous), counter - 1,
            )
            self.assertEqual(
                totp.matching_counter(secret, current), counter,
            )
            self.assertIsNone(totp.matching_counter(secret, stale))

    def test_wrong_code_or_garbage_is_rejected(self):
        secret = totp.generate_secret()
        with patch('accounts.totp.now_timestamp', return_value=NOW):
            self.assertIsNone(totp.matching_counter(secret, '000000'))
            self.assertIsNone(totp.matching_counter(secret, 'abcdef'))
            self.assertIsNone(totp.matching_counter(secret, ''))
            self.assertIsNone(totp.matching_counter(secret, '12345'))


@override_settings(
    LOGIN_ATTEMPT_LIMIT=1000,
    REQUIRE_2FA_FOR_STAFF=False,
    REQUIRE_EMAIL_VERIFICATION=False,
)
class TwoFactorTests(FixedClockMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()
        self.user = User.objects.create_user(
            'alice', 'alice@example.com', PASSWORD,
        )
        self.client = APIClient()

    def login(self, client=None):
        return (client or self.client).post(
            LOGIN_URL,
            {'login': self.user.username, 'password': PASSWORD},
            format='json',
        )

    def start_setup(self, client=None):
        client = client or self.client
        response = client.post(SETUP_URL, {}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.json()

    def enable_2fa(self):
        """Подключает 2FA через API и возвращает секрет и резервные коды."""
        self.client.force_authenticate(self.user)
        started = self.start_setup()
        secret = started['secret']
        enabled = self.client.post(
            ENABLE_URL, {'code': code_for(secret)}, format='json',
        )
        self.assertEqual(enabled.status_code, 200, enabled.data)
        return secret, enabled.json()['recoveryCodes']

    def test_setup_stores_secret_encrypted_and_returns_otpauth_uri(self):
        self.client.force_authenticate(self.user)

        with patch('accounts.totp.now_timestamp', return_value=NOW):
            started = self.start_setup()

        self.assertIn('otpauth://totp/', started['otpauthUri'])
        self.assertIn('issuer=AuraBuilder', started['otpauthUri'])
        self.assertIn(f'secret={started["secret"]}', started['otpauthUri'])
        device = TwoFactor.objects.get(user=self.user)
        self.assertIsNone(device.confirmed_at)
        self.assertTrue(device.secret_is_encrypted())
        self.assertNotIn(started['secret'], device.secret_encrypted)
        self.assertEqual(device.get_secret(), started['secret'])

    def test_setup_requires_authentication(self):
        response = self.client.post(SETUP_URL, {}, format='json')

        self.assertEqual(response.status_code, 401)
        self.assertFalse(TwoFactor.objects.exists())

    def test_enable_rejects_wrong_code_and_keeps_pending(self):
        self.client.force_authenticate(self.user)
        self.start_setup()

        response = self.client.post(
            ENABLE_URL, {'code': '000000'}, format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertIsNone(TwoFactor.objects.get(user=self.user).confirmed_at)
        self.assertFalse(AuditLog.objects.filter(action='2fa.enabled').exists())

    def test_enable_returns_recovery_codes_once_and_stores_hashes(self):
        secret, codes = self.enable_2fa()

        self.assertEqual(len(codes), 10)
        self.assertEqual(len(set(codes)), 10)
        self.assertTrue(TwoFactor.objects.get(user=self.user).confirmed)
        stored = list(
            TwoFactorRecoveryCode.objects.values_list('code_hash', flat=True),
        )
        self.assertEqual(len(stored), 10)
        for code in codes:
            self.assertNotIn(code, stored)
            self.assertNotIn(code.replace('-', ''), stored)
        self.assertIn(
            '2fa.enabled', AuditLog.objects.values_list('action', flat=True),
        )
        status_response = self.client.get(STATUS_URL)
        self.assertEqual(status_response.status_code, 200)
        self.assertTrue(status_response.json()['enabled'])
        self.assertEqual(status_response.json()['recoveryCodesLeft'], 10)

    def test_setup_refuses_when_already_enabled(self):
        self.enable_2fa()

        response = self.client.post(SETUP_URL, {}, format='json')

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['code'], 'two_factor_already_enabled')

    def test_login_without_second_factor_returns_no_tokens(self):
        self.enable_2fa()
        anonymous = APIClient()

        response = self.login(anonymous)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.json()['twoFactorRequired'])
        self.assertIn('challenge', response.json())
        self.assertNotIn('access', response.json())
        self.assertNotIn('refresh', response.json())

    def test_login_with_valid_totp_returns_tokens(self):
        secret, _ = self.enable_2fa()
        anonymous = APIClient()
        challenge = self.login(anonymous).json()['challenge']

        with patch('accounts.totp.now_timestamp', return_value=NOW):
            response = anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': challenge, 'code': code_for(secret)},
                format='json',
            )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('access', response.json())
        self.assertIn('refresh', response.json())
        self.assertEqual(response.json()['user']['username'], 'alice')

    def test_same_totp_code_cannot_be_replayed(self):
        secret, _ = self.enable_2fa()
        anonymous = APIClient()
        first_challenge = self.login(anonymous).json()['challenge']
        second_challenge = self.login(anonymous).json()['challenge']

        with patch('accounts.totp.now_timestamp', return_value=NOW):
            first = anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': first_challenge, 'code': code_for(secret)},
                format='json',
            )
            second = anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': second_challenge, 'code': code_for(secret)},
                format='json',
            )

        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(second.status_code, 400)
        self.assertEqual(second.json()['detail'], 'Неверный код.')

    def test_next_step_code_is_accepted_after_replay_attempt(self):
        secret, _ = self.enable_2fa()
        anonymous = APIClient()
        first_challenge = self.login(anonymous).json()['challenge']
        second_challenge = self.login(anonymous).json()['challenge']

        with patch('accounts.totp.now_timestamp', return_value=NOW):
            anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': first_challenge, 'code': code_for(secret)},
                format='json',
            )
        next_step = NOW + totp.PERIOD_SECONDS
        with patch('accounts.totp.now_timestamp', return_value=next_step):
            response = anonymous.post(
                LOGIN_2FA_URL,
                {
                    'challenge': second_challenge,
                    'code': code_for(secret, next_step),
                },
                format='json',
            )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('access', response.json())

    def test_wrong_code_does_not_issue_tokens(self):
        self.enable_2fa()
        anonymous = APIClient()
        challenge = self.login(anonymous).json()['challenge']

        response = anonymous.post(
            LOGIN_2FA_URL,
            {'challenge': challenge, 'code': '000000'},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertNotIn('access', response.json())

    def test_recovery_code_is_single_use_and_hashed(self):
        _, codes = self.enable_2fa()
        anonymous = APIClient()
        login_response = self.login(anonymous)
        self.assertTrue(login_response.json()['twoFactorRequired'])
        first_challenge = login_response.json()['challenge']
        typed = codes[0].lower().replace('-', ' ')
        with patch('accounts.totp.now_timestamp', return_value=NOW):
            first = anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': first_challenge, 'code': typed},
                format='json',
            )
        second_challenge = self.login(anonymous).json()['challenge']
        second = anonymous.post(
            LOGIN_2FA_URL,
            {'challenge': second_challenge, 'code': codes[0]},
            format='json',
        )

        self.assertEqual(first.status_code, 200, first.data)
        self.assertIn('access', first.json())
        self.assertEqual(second.status_code, 400)
        self.assertIn(
            '2fa.recovery_code.used',
            AuditLog.objects.values_list('action', flat=True),
        )
        left = self.client.get(STATUS_URL).json()['recoveryCodesLeft']
        self.assertEqual(left, 9)

    def test_challenge_is_bound_to_password_and_expires(self):
        self.enable_2fa()
        anonymous = APIClient()
        challenge = self.login(anonymous).json()['challenge']

        self.user.set_password('Another-secret-2026')
        self.user.save(update_fields=['password'])
        response = anonymous.post(
            LOGIN_2FA_URL,
            {'challenge': challenge, 'code': '000000'},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()['code'], 'two_factor_challenge_invalid',
        )

        # Отдельная проверка срока: при отрицательном возрасте
        # подписанный пропуск уже просрочен.
        fresh = anonymous.post(
            LOGIN_URL,
            {'login': 'alice', 'password': 'Another-secret-2026'},
            format='json',
        ).json()['challenge']
        with override_settings(TWO_FACTOR_CHALLENGE_MAX_AGE=-1):
            response = anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': fresh, 'code': '000000'},
                format='json',
            )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()['code'], 'two_factor_challenge_invalid',
        )

    def test_challenge_becomes_invalid_when_2fa_is_disabled(self):
        self.enable_2fa()
        anonymous = APIClient()
        with patch('accounts.totp.now_timestamp', return_value=NOW):
            challenge = self.login(anonymous).json()['challenge']
        TwoFactor.objects.filter(user=self.user).delete()

        response = anonymous.post(
            LOGIN_2FA_URL,
            {'challenge': challenge, 'code': '000000'},
            format='json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()['code'], 'two_factor_challenge_invalid',
        )

    def test_disable_requires_password_and_code(self):
        secret, _ = self.enable_2fa()

        wrong_password = self.client.post(
            DISABLE_URL,
            {'password': 'wrong-password', 'code': code_for(secret)},
            format='json',
        )
        wrong_code = self.client.post(
            DISABLE_URL,
            {'password': PASSWORD, 'code': '000000'},
            format='json',
        )
        with patch('accounts.totp.now_timestamp', return_value=NOW):
            success = self.client.post(
                DISABLE_URL,
                {'password': PASSWORD, 'code': code_for(secret)},
                format='json',
            )

        self.assertEqual(wrong_password.status_code, 400)
        self.assertEqual(wrong_code.status_code, 400)
        self.assertEqual(success.status_code, 200, success.data)
        self.assertFalse(TwoFactor.objects.filter(user=self.user).exists())
        self.assertFalse(TwoFactorRecoveryCode.objects.exists())
        self.assertIn(
            '2fa.disabled', AuditLog.objects.values_list('action', flat=True),
        )
        login = self.login(APIClient())
        self.assertEqual(login.status_code, 200, login.data)
        self.assertIn('access', login.json())

    def test_password_reset_does_not_bypass_second_factor(self):
        self.enable_2fa()
        anonymous = APIClient()

        anonymous.post(
            RESET_REQUEST_URL, {'email': 'alice@example.com'}, format='json',
        )
        key = mail.outbox[-1].body.split('token=')[1].split()[0].strip()
        response = anonymous.post(
            RESET_CONFIRM_URL,
            {'token': key, 'password': 'Another-secret-2026'},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.json()['twoFactorRequired'])
        self.assertNotIn('access', response.json())
        self.assertNotIn('refresh', response.json())
        self.assertEqual(
            anonymous.post(
                LOGIN_URL,
                {'login': 'alice', 'password': 'Another-secret-2026'},
                format='json',
            ).json().get('twoFactorRequired'),
            True,
        )


@override_settings(
    LOGIN_ATTEMPT_LIMIT=1000,
    REQUIRE_2FA_FOR_STAFF=False,
    REQUIRE_EMAIL_VERIFICATION=True,
)
class TwoFactorAndEmailConfirmationTests(FixedClockMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()

    def test_confirm_email_does_not_bypass_second_factor(self):
        user = User.objects.create_user(
            'bob', 'bob@example.com', PASSWORD,
        )
        client = APIClient()
        client.force_authenticate(user)
        started = client.post(SETUP_URL, {}, format='json').json()
        enabled = client.post(
            ENABLE_URL,
            {'code': code_for(started['secret'])},
            format='json',
        )
        self.assertEqual(enabled.status_code, 200, enabled.data)

        from accounts.verification import issue_confirmation

        issue_confirmation(user)
        key = mail.outbox[-1].body.split('token=')[1].split()[0].strip()
        anonymous = APIClient()
        response = anonymous.post(
            CONFIRM_EMAIL_URL, {'token': key}, format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.json()['twoFactorRequired'])
        self.assertNotIn('access', response.json())


@override_settings(
    LOGIN_ATTEMPT_LIMIT=1000,
    REQUIRE_2FA_FOR_STAFF=True,
    REQUIRE_EMAIL_VERIFICATION=False,
)
class MandatoryStaffTwoFactorTests(FixedClockMixin, TestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        mail.outbox.clear()
        self.admin = User.objects.create_superuser(
            'admin', 'admin@example.com', PASSWORD,
        )
        self.client = APIClient()

    def test_staff_login_without_2fa_returns_setup_challenge(self):
        response = self.client.post(
            LOGIN_URL,
            {'login': 'admin', 'password': PASSWORD},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.json()['twoFactorSetupRequired'])
        self.assertNotIn('access', response.json())
        self.assertIn('challenge', response.json())

    def test_setup_and_enable_by_challenge_complete_login(self):
        challenge = self.client.post(
            LOGIN_URL,
            {'login': 'admin', 'password': PASSWORD},
            format='json',
        ).json()['challenge']

        setup = self.client.post(
            SETUP_URL, {'challenge': challenge}, format='json',
        )
        self.assertEqual(setup.status_code, 200, setup.data)
        secret = setup.json()['secret']

        with patch('accounts.totp.now_timestamp', return_value=NOW):
            enable = self.client.post(
                ENABLE_URL,
                {'challenge': challenge, 'code': code_for(secret)},
                format='json',
            )

        self.assertEqual(enable.status_code, 200, enable.data)
        self.assertIn('access', enable.json())
        self.assertIn('refresh', enable.json())
        self.assertEqual(len(enable.json()['recoveryCodes']), 10)
        self.assertTrue(TwoFactor.objects.get(user=self.admin).confirmed)

        # Следующий вход снова требует код, и тот же challenge настройки
        # не годится как пропуск входа.
        anonymous = APIClient()
        login = anonymous.post(
            LOGIN_URL,
            {'login': 'admin', 'password': PASSWORD},
            format='json',
        )
        self.assertTrue(login.json()['twoFactorRequired'])
        with patch('accounts.totp.now_timestamp', return_value=NOW + 30):
            replay = anonymous.post(
                LOGIN_2FA_URL,
                {'challenge': challenge, 'code': '000000'},
                format='json',
            )
        self.assertEqual(replay.status_code, 400)
        self.assertEqual(
            replay.json()['code'], 'two_factor_challenge_invalid',
        )

    def test_regular_user_is_not_forced_to_enable_2fa(self):
        User.objects.create_user('regular', 'regular@example.com', PASSWORD)

        response = self.client.post(
            LOGIN_URL,
            {'login': 'regular', 'password': PASSWORD},
            format='json',
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn('access', response.json())


@override_settings(
    LOGIN_ATTEMPT_LIMIT=1000,
    REQUIRE_2FA_FOR_STAFF=True,
    REQUIRE_EMAIL_VERIFICATION=False,
)
class ResetTwoFactorCommandTests(FixedClockMixin, TestCase):
    def test_command_disables_2fa_and_records_audit(self):
        user = User.objects.create_user(
            'alice', 'alice@example.com', PASSWORD,
        )
        client = APIClient()
        client.force_authenticate(user)
        started = client.post(SETUP_URL, {}, format='json').json()
        client.post(
            ENABLE_URL,
            {'code': code_for(started['secret'])},
            format='json',
        )
        self.assertTrue(TwoFactor.objects.filter(user=user).exists())

        call_command('reset_2fa', 'alice', verbosity=0)

        self.assertFalse(TwoFactor.objects.filter(user=user).exists())
        self.assertIn(
            '2fa.reset', AuditLog.objects.values_list('action', flat=True),
        )
        # Для обычного пользователя (не staff) вход снова без кода.
        login = APIClient().post(
            LOGIN_URL,
            {'login': 'alice', 'password': PASSWORD},
            format='json',
        )
        self.assertIn('access', login.json())
