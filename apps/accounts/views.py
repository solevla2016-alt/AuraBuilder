"""Представления аутентификации: регистрация, вход, refresh, выход, профиль.

Почему не ViewSet: у этих действий разные контракты. Вход отдаёт пару
токенов, refresh — новый access, регистрация — профиль без токенов
(сначала подтверждение email, ТЗ п.9.3). Общий ViewSet заставил бы
описать четыре разных ответа в одном методе create.

Отдельно про ограничение частоты: 5 попыток за 10 минут на IP
(ТЗ п.7.7). Счётчик живёт в DRF (throttle_scope), а не здесь: иначе
он считался бы в процессе каждого воркера отдельно и перестал бы
работать с несколькими репликами.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenRefreshView

from . import downloads
from .email_status import email_verification_required
from .models import UserConsent
from .serializers import (
    ConsentSerializer,
    LoginSerializer,
    RegisterSerializer,
    UserSerializer,
    record_consent,
)
from .permissions import IsAuthenticatedUser
from .sessions import issue_login_tokens
from .two_factor import (
    PURPOSE_LOGIN,
    PURPOSE_SETUP,
    make_challenge,
    two_factor_enabled,
    two_factor_required,
)
from .verification import issue_confirmation

User = get_user_model()


class RegisterView(APIView):
    """Регистрация.

    Токены не выдаются: ТЗ п.9.3 требует подтверждения email перед
    входом. Когда подтверждение включено, сервер сразу отправляет
    письмо со ссылкой, а вход до перехода по ней отвечает отказом с
    подсказкой. Флаг в ответе говорит клиенту, ждать ли письмо: при
    выключенной проверке (локальная разработка, self-hosted) аккаунт
    готов сразу, и экран входа не должен отправлять человека к почте,
    куда ничего не приходило.

    В self-hosted регистрация закрыта (REGISTRATION_OPEN=False):
    установка принадлежит одной организации, и первый аккаунт создаёт
    администратор командой createsuperuser. Проверка стоит здесь, а не
    в сериализаторе: это правило режима сервера, и оно должно отвечать
    до валидации полей — иначе человек с хорошим паролем всё равно
    получил бы «регистрация закрыта» после заполнения формы.
    """

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    def post(self, request):
        if not settings.REGISTRATION_OPEN:
            return Response(
                {
                    'detail': (
                        'Регистрация на этом сервере закрыта. '
                        'Аккаунт создаёт администратор.'
                    ),
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        record_consent(request, user)
        verification_required = email_verification_required()
        if verification_required:
            issue_confirmation(user, request)
        return Response(
            {
                'user': UserSerializer(user).data,
                'emailVerificationRequired': verification_required,
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    """Вход по логину или email с выдачей пары токенов."""

    permission_classes = [AllowAny]
    throttle_scope = 'login'

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        if not serializer.is_valid():
            errors = serializer.errors
            non_field = errors.get('non_field_errors')
            if non_field and getattr(non_field[0], 'code', None) == (
                'email_not_verified'
            ):
                # Клиенту нужен плоский код: по нему экран входа
                # открывает форму повторной отправки письма, не сверяя
                # текст сообщения.
                return Response(
                    {
                        'detail': str(non_field[0]),
                        'code': 'email_not_verified',
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            raise ValidationError(errors)
        user = serializer.validated_data['user']

        # Пароль верный, но это ещё не полный вход. Если 2FA включена,
        # токенов до кода нет. Администратору платформы без 2FA токены
        # тоже не выдаются: challenge позволяет только настроить второй
        # фактор (ТЗ п.7.7.3).
        if two_factor_enabled(user):
            return Response({
                'twoFactorRequired': True,
                'challenge': make_challenge(user, PURPOSE_LOGIN),
            })
        if two_factor_required(user):
            return Response({
                'twoFactorSetupRequired': True,
                'challenge': make_challenge(user, PURPOSE_SETUP),
            })
        return Response(issue_login_tokens(user))


class LogoutView(APIView):
    """Выход: refresh-токен отзывается.

    Access-токен живёт 15 минут (ТЗ п.7.7) и отозвать его нельзя —
    он уже отправлен клиенту. Поэтому выход «отзывает будущее»:
    refresh больше не работает, а текущий access истечёт сам. Полная
    отзывность потребовала бы хранилища выданных access-токенов.
    """

    permission_classes = [IsAuthenticatedUser]

    def post(self, request):
        refresh = request.data.get('refresh')
        if not refresh:
            return Response(
                {'refresh': 'Требуется refresh-токен.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            RefreshToken(refresh).blacklist()
        except TokenError:
            # Токен уже отозван или подделан: результат для пользователя
            # тот же — он вышел, а сообщение об ошибке только пугает.
            pass
        return Response(status=status.HTTP_204_NO_CONTENT)


class RefreshView(TokenRefreshView):
    """Обновление access-токена.

    Ротация включена в настройках: после обновления старый refresh
    перестаёт работать. Если им воспользуются повторно — значит, токен
    был украден, и можно отозвать всё семейство.
    """

    permission_classes = [AllowAny]
    throttle_scope = 'login'


class MeView(APIView):
    """Профиль текущего пользователя."""

    permission_classes = [IsAuthenticatedUser]

    def get(self, request):
        return Response(UserSerializer(request.user).data)


class ConsentView(APIView):
    """Согласие на обработку персональных данных и его отзыв.

    Отзыв — отдельное действие, а не поле профиля: он требует записи
    времени и необратим по смыслу. Вернуть согласие можно новой
    записью, и в журнале останутся оба факта.
    """

    permission_classes = [IsAuthenticatedUser]

    def get(self, request):
        consents = UserConsent.objects.filter(user=request.user)[:20]
        return Response(ConsentSerializer(consents, many=True).data)

    def delete(self, request):
        consent = UserConsent.objects.filter(
            user=request.user, revoked_at__isnull=True
        ).first()
        if consent is None:
            return Response(
                {'detail': 'Активного согласия нет.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        consent.revoked_at = timezone.now()
        consent.save(update_fields=['revoked_at'])
        return Response(ConsentSerializer(consent).data)


class DownloadTicketView(APIView):
    """Выдаёт короткоживущий тикет на адрес скачивания.

    Требует обычной авторизации: тикет — это замена заголовку только
    для перехода браузера, а не способ скачать чужой проект. Права на
    сам файл всё равно проверяет endpoint экспорта.
    """

    permission_classes = [IsAuthenticatedUser]

    def post(self, request):
        path = downloads.normalize_path(request.data.get('path'))
        if path is None:
            return Response(
                {'detail': 'Ссылка на этот адрес не выдаётся.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({
            'ticket': downloads.issue_ticket(request.user, path),
            'expiresIn': downloads.TICKET_TTL_SECONDS,
        })
