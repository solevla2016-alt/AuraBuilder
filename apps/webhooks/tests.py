"""Вебхуки: подписки, подпись и журнал доставок.

Проверяется поведение, а не наличие кода: подходящий вебхук получает
событие с проверяемой подписью, неподходящий — нет, сбой приёмника не
ломает публикацию, а повтор ограничен и не оживляет выключенные
подписки.
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import io
import json
import socket
import threading
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from accounts.models import Membership, Role
from projects.events import record
from projects.models import Project, ProjectEvent
from webhooks import network
from webhooks.models import (
    MAX_ATTEMPTS,
    MAX_DELIVERIES,
    MAX_WEBHOOKS,
    Webhook,
    WebhookDelivery,
)
from webhooks.service import _post, payload_body, sign

User = get_user_model()


class WebhookBase(APITestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            'owner', 'owner@example.com', 'owner-pass-123',
        )
        self.project = Project.objects.create(name='Сайт', owner=self.owner)
        self.client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {self._token("owner", "owner-pass-123")}',
        )
        self.url = f'/api/projects/{self.project.id}/webhooks/'

        # Разрешение имён подменяется: тесты не должны зависеть от DNS.
        # example.com — единственное имя в запросах через API; остальные
        # адреса разрешаются как есть, поэтому литеральные 127.0.0.1 и
        # 169.254.169.254 проверяются настоящей логикой, без сети.
        real_resolve = network.resolve

        def resolve(host: str, port: int):
            if host == 'example.com':
                return [(socket.AF_INET, ('93.184.216.34', port))]
            return real_resolve(host, port)

        resolver = mock.patch(
            'webhooks.network.resolve', side_effect=resolve,
        )
        resolver.start()
        self.addCleanup(resolver.stop)

    def _token(self, login: str, password: str) -> str:
        response = self.client.post(
            '/api/auth/login/', {'login': login, 'password': password},
            format='json',
        )
        return response.data['access']

    def _client(self, username: str, role: str):
        user = User.objects.create_user(username, password='member-pass')
        Membership.objects.create(
            project=self.project, user=user, role=role,
        )
        client = self.client_class()
        client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {self._token(username, "member-pass")}',
        )
        return client

    def _create_hook(self, url='https://example.com/hook', events=None,
                     active=True) -> Webhook:
        return Webhook.objects.create(
            project=self.project,
            url=url,
            events=events or [],
            active=active,
        )

    def _delivery(self, hook) -> WebhookDelivery:
        return hook.deliveries.first()


class WebhookApiTests(WebhookBase):
    def test_list_returns_event_catalog_and_limit(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['limit'], MAX_WEBHOOKS)
        self.assertEqual(
            [item['id'] for item in response.data['events']],
            [value for value, _label in ProjectEvent.KIND_CHOICES],
        )
        self.assertEqual(response.data['webhooks'], [])

    def test_only_integration_managers_manage(self):
        editor = self._client('editor', Role.EDITOR)
        self.assertEqual(
            editor.get(self.url).status_code, status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            editor.post(self.url, {'url': 'https://example.com/h'},
                        format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        developer = self._client('developer', Role.DEV)
        created = developer.post(
            self.url, {'url': 'https://example.com/h'}, format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED,
                         created.data)

    def test_stranger_does_not_see_project(self):
        stranger = User.objects.create_user('stranger', password='stranger-pass')
        client = self.client_class()
        client.credentials(
            HTTP_AUTHORIZATION=f'Bearer {self._token("stranger", "stranger-pass")}',
        )
        self.assertEqual(
            client.get(self.url).status_code, status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(stranger.username, 'stranger')

    def test_create_validates_address(self):
        for url in ('', 'ftp://example.com/h', 'javascript:alert(1)',
                    'example.com/hook'):
            response = self.client.post(self.url, {'url': url}, format='json')
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST,
                             url)

    def test_create_returns_secret_and_can_be_deleted(self):
        created = self.client.post(
            self.url, {'url': 'https://example.com/hook'}, format='json',
        )
        self.assertEqual(created.status_code, status.HTTP_201_CREATED,
                         created.data)
        self.assertTrue(created.data['active'])
        self.assertEqual(created.data['events'], [])
        self.assertGreaterEqual(len(created.data['secret']), 32)

        listing = self.client.get(self.url)
        self.assertEqual(len(listing.data['webhooks']), 1)

        removed = self.client.delete(
            f'{self.url}{created.data["id"]}/',
        )
        self.assertEqual(removed.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(self.project.webhooks.count(), 0)

    def test_limit_is_enforced(self):
        for index in range(MAX_WEBHOOKS):
            self._create_hook(url=f'https://example.com/{index}')
        response = self.client.post(
            self.url, {'url': 'https://example.com/extra'}, format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)

    def test_unknown_event_is_refused(self):
        response = self.client.post(
            self.url,
            {'url': 'https://example.com/h', 'events': ['publish', 'no-such']},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_patch_changes_address_events_and_state(self):
        hook = self._create_hook(events=['publish'])
        response = self.client.patch(
            f'{self.url}{hook.id}/',
            {'url': 'https://example.com/new', 'events': [],
             'active': False},
            format='json',
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        hook.refresh_from_db()
        self.assertEqual(hook.url, 'https://example.com/new')
        self.assertEqual(hook.events, [])
        self.assertFalse(hook.active)

    def test_rotation_changes_secret(self):
        hook = self._create_hook()
        old = hook.secret
        response = self.client.post(f'{self.url}{hook.id}/rotate/')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        hook.refresh_from_db()
        self.assertNotEqual(hook.secret, old)

    def test_foreign_project_is_hidden(self):
        other = Project.objects.create(name='Чужой', owner=self.owner)
        foreign = Webhook.objects.create(project=other, url='https://e.com/h')
        response = self.client.get(f'{self.url}{foreign.id}/')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_source_of_another_project_is_hidden(self):
        other = Project.objects.create(name='Чужой', owner=self.owner)
        foreign = Webhook.objects.create(
            project=other, url='https://example.com/foreign',
        )
        response = self.client.delete(f'{self.url}{foreign.id}/')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(Webhook.objects.filter(pk=foreign.pk).exists())


class DeliveryTests(WebhookBase):
    def test_event_reaches_matching_hook_with_signature(self):
        hook = self._create_hook(events=[])
        with mock.patch('webhooks.service._post',
                        return_value=(202, '')) as post:
            event = record(
                self.project, ProjectEvent.KIND_PUBLISH, 'Сайт опубликован',
            )

        self.assertIsNotNone(event)
        self.assertEqual(post.call_count, 1)
        url, body, headers = post.call_args.args
        self.assertEqual(url, hook.url)
        self.assertEqual(headers['X-Aura-Event'], ProjectEvent.KIND_PUBLISH)
        self.assertEqual(
            headers['X-Aura-Signature'], sign(hook.secret, body),
        )
        expected = hmac.new(
            hook.secret.encode('utf-8'), body, hashlib.sha256,
        ).hexdigest()
        self.assertEqual(headers['X-Aura-Signature'], f'sha256={expected}')

        payload = json.loads(body)
        self.assertEqual(payload['event']['kind'], ProjectEvent.KIND_PUBLISH)
        self.assertEqual(payload['event']['message'], 'Сайт опубликован')
        self.assertEqual(payload['project']['name'], 'Сайт')
        self.assertEqual(headers['X-Aura-Delivery'], payload['delivery'])

        delivery = self._delivery(hook)
        self.assertEqual(delivery.status, WebhookDelivery.STATUS_OK)
        self.assertEqual(delivery.attempts, 1)
        self.assertEqual(delivery.response_code, 202)
        self.assertIsNotNone(delivery.delivered_at)

    def test_hook_with_selected_events_is_selective(self):
        selected = self._create_hook(url='https://example.com/pub',
                                     events=[ProjectEvent.KIND_PUBLISH])
        everything = self._create_hook(url='https://example.com/all',
                                       events=[])
        with mock.patch('webhooks.service._post', return_value=(200, '')):
            record(self.project, ProjectEvent.KIND_DEPLOY, 'Выложено')
            record(self.project, ProjectEvent.KIND_PUBLISH, 'Опубликовано')

        self.assertEqual(selected.deliveries.count(), 1)
        self.assertEqual(
            self._delivery(selected).event_kind, ProjectEvent.KIND_PUBLISH,
        )
        self.assertEqual(everything.deliveries.count(), 2)

    def test_inactive_hook_receives_nothing(self):
        hook = self._create_hook(active=False)
        with mock.patch('webhooks.service._post', return_value=(200, '')) as post:
            record(self.project, ProjectEvent.KIND_PUBLISH, 'Опубликовано')
        post.assert_not_called()
        self.assertEqual(hook.deliveries.count(), 0)

    def test_failed_delivery_does_not_break_event(self):
        hook = self._create_hook()
        with mock.patch('webhooks.service._post',
                        return_value=(500, 'HTTP 500: Server Error')):
            event = record(
                self.project, ProjectEvent.KIND_DEPLOY, 'Ошибка выкладки',
            )

        self.assertIsNotNone(event)
        self.assertTrue(ProjectEvent.objects.filter(pk=event.pk).exists())
        delivery = self._delivery(hook)
        self.assertEqual(delivery.status, WebhookDelivery.STATUS_FAILED)
        self.assertEqual(delivery.attempts, 1)
        self.assertEqual(delivery.response_code, 500)
        self.assertEqual(delivery.error, 'HTTP 500: Server Error')
        self.assertIsNone(delivery.delivered_at)

    def test_delivery_history_is_bounded(self):
        hook = self._create_hook()
        with mock.patch('webhooks.service.MAX_DELIVERIES', 2), \
                mock.patch('webhooks.service._post', return_value=(200, '')):
            for index in range(4):
                record(self.project, ProjectEvent.KIND_BUILD,
                       f'Сборка {index}')
        self.assertEqual(hook.deliveries.count(), 2)

    def test_manual_retry_ignores_automatic_limit(self):
        hook = self._create_hook()
        delivery = WebhookDelivery.objects.create(
            webhook=hook,
            event_kind=ProjectEvent.KIND_PUBLISH,
            payload={'event': {'kind': ProjectEvent.KIND_PUBLISH}},
            attempts=MAX_ATTEMPTS,
        )
        with mock.patch('webhooks.service._post', return_value=(204, '')):
            response = self.client.post(
                f'{self.url}{hook.id}/deliveries/{delivery.id}/retry/',
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, WebhookDelivery.STATUS_OK)
        self.assertEqual(delivery.attempts, MAX_ATTEMPTS + 1)

    def test_retry_command_respects_attempt_limit(self):
        hook = self._create_hook()
        retryable = WebhookDelivery.objects.create(
            webhook=hook,
            event_kind=ProjectEvent.KIND_BUILD,
            payload={'event': {'kind': ProjectEvent.KIND_BUILD}},
            attempts=1,
        )
        exhausted = WebhookDelivery.objects.create(
            webhook=hook,
            event_kind=ProjectEvent.KIND_BUILD,
            payload={'event': {'kind': ProjectEvent.KIND_BUILD}},
            attempts=MAX_ATTEMPTS,
        )
        with mock.patch('webhooks.service._post', return_value=(200, '')):
            call_command('retry_webhooks', stdout=io.StringIO())

        retryable.refresh_from_db()
        exhausted.refresh_from_db()
        self.assertEqual(retryable.status, WebhookDelivery.STATUS_OK)
        self.assertEqual(retryable.attempts, 2)
        self.assertEqual(exhausted.attempts, MAX_ATTEMPTS)
        self.assertEqual(exhausted.status, WebhookDelivery.STATUS_FAILED)

    def test_retry_command_skips_disabled_hooks(self):
        hook = self._create_hook(active=False)
        delivery = WebhookDelivery.objects.create(
            webhook=hook,
            event_kind=ProjectEvent.KIND_BUILD,
            payload={},
            attempts=1,
        )
        with mock.patch('webhooks.service._post', return_value=(200, '')) as post:
            call_command('retry_webhooks', stdout=io.StringIO())
        post.assert_not_called()
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, WebhookDelivery.STATUS_FAILED)


class SignatureTests(WebhookBase):
    def test_signature_matches_manual_hmac(self):
        body = payload_body({'event': {'kind': 'publish'}})
        digest = hmac.new(
            b's3cret', body, hashlib.sha256,
        ).hexdigest()
        self.assertEqual(sign('s3cret', body), f'sha256={digest}')

    def test_signature_changes_with_secret_and_body(self):
        body = b'{"a":1}'
        self.assertNotEqual(sign('one', body), sign('two', body))
        self.assertNotEqual(sign('one', body), sign('one', b'{"a":2}'))


class WebhookAddressTests(WebhookBase):
    """Адрес вебхука не должен превращаться в SSRF.

    Вебхук — запрос от имени платформы на адрес, который задаёт
    участник проекта. Без проверки адреса через него можно было бы
    прочитать метаданные облака или достучаться до внутренних сервисов.
    """

    def create(self, url: str):
        return self.client.post(self.url, {'url': url}, format='json')

    def test_loopback_is_rejected(self):
        response = self.create('http://127.0.0.1:8000/api/health/')
        self.assertEqual(
            response.status_code, status.HTTP_400_BAD_REQUEST, response.data,
        )
        self.assertIn('внутреннюю сеть', response.data['detail'])
        self.assertFalse(self.project.webhooks.exists())

    def test_cloud_metadata_is_rejected(self):
        response = self.create('http://169.254.169.254/latest/meta-data/')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('внутреннюю сеть', response.data['detail'])

    def test_name_resolving_inside_is_rejected(self):
        # Публичное имя — ещё не гарантия: DNS может указывать на
        # внутренний адрес. Проверяются все адреса, в которые оно
        # разрешается.
        with mock.patch(
            'webhooks.network.socket.getaddrinfo',
            return_value=[(
                socket.AF_INET, socket.SOCK_STREAM, 6, '',
                ('10.1.2.3', 443),
            )],
        ):
            response = self.create('https://internal.example/hook')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('внутреннюю сеть', response.data['detail'])

    def test_login_in_address_cannot_disguise_host(self):
        # http://example.com@127.0.0.1/ выглядит как example.com, но
        # ведёт на 127.0.0.1. Логин в адресе вебхука не нужен.
        response = self.create('http://example.com@127.0.0.1/hook')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('логин', response.data['detail'])

    @override_settings(WEBHOOK_ALLOW_PRIVATE_NETWORKS=True)
    def test_internal_address_is_allowed_only_with_flag(self):
        # Исключение для установок, где приёмники живут в закрытой
        # сети. Включается осознанно, по умолчанию выключено.
        response = self.create('http://127.0.0.1:9000/hook')
        self.assertEqual(
            response.status_code, status.HTTP_201_CREATED, response.data,
        )

    def test_address_is_rechecked_at_send_time(self):
        # Между сохранением и отправкой DNS может измениться
        # (DNS rebinding). Отправка обязана это заметить.
        with mock.patch(
            'webhooks.network.socket.getaddrinfo',
            return_value=[(
                socket.AF_INET, socket.SOCK_STREAM, 6, '',
                ('127.0.0.1', 80),
            )],
        ):
            code, error = _post('http://receiver.example/hook', b'{}', {})
        self.assertIsNone(code)
        self.assertIn('адрес отклонён', error)
        self.assertIn('внутреннюю сеть', error)


class _Receiver(http.server.BaseHTTPRequestHandler):
    """Приёмник для проверки подключения: отвечает и записывает запрос."""

    def do_POST(self):  # noqa: N802 — имя задано http.server
        length = int(self.headers.get('Content-Length', 0))
        self.rfile.read(length)
        self.server.hits.append({
            'path': self.path,
            'host': self.headers.get('Host'),
        })
        if self.path == '/redirect':
            self.send_response(302)
            self.send_header('Location', 'http://169.254.169.254/')
            self.end_headers()
        else:
            self.send_response(204)
            self.end_headers()

    def log_message(self, *args):
        # Тестовый сервер не должен засорять вывод прогона.
        pass


class NetworkTests(SimpleTestCase):
    """Соединение идёт по проверенному IP, а редиректы не выполняются."""

    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(
            ('127.0.0.1', 0), _Receiver,
        )
        self.server.hits = []
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True,
        )
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]

    def _post(self, path: str = '/hook'):
        addresses = [(socket.AF_INET, ('127.0.0.1', self.port))]
        with mock.patch(
            'webhooks.network.resolve', return_value=addresses,
        ):
            return network.post(
                f'http://receiver.example:{self.port}{path}',
                b'{"a":1}',
                {'Content-Type': 'application/json'},
                timeout=3,
            )

    def test_connects_to_resolved_ip_and_keeps_host_header(self):
        # Адрес взят из проверенного resolve(), а имя осталось в Host:
        # иначе виртуальные хосты и TLS-сертификаты перестали бы
        # совпадать.
        code, error = self._post()
        self.assertEqual((code, error), (204, ''))
        self.assertEqual(self.server.hits[0]['path'], '/hook')
        self.assertEqual(
            self.server.hits[0]['host'], f'receiver.example:{self.port}',
        )

    def test_redirect_is_not_followed(self):
        # Публичный адрес мог бы перенаправить запрос на внутренний.
        # Ответ 3xx — это отказ приёмника, а не приглашение сходить
        # по другому адресу.
        code, error = self._post('/redirect')
        self.assertEqual(code, 302)
        self.assertIn('не ходят по редиректам', error)
        self.assertEqual(len(self.server.hits), 1)

    def test_non_ascii_path_is_percent_encoded(self):
        # http.client умеет только ASCII: без кодирования путь с
        # кириллицей падал бы исключением вместо доставки.
        code, error = self._post('/путь к приёмнику')
        self.assertEqual((code, error), (204, ''))
        self.assertTrue(
            self.server.hits[0]['path'].startswith('/%D0%BF'),
            self.server.hits[0]['path'],
        )
