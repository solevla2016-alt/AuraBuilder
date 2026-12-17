"""Маршруты аутентификации и управления доступом (ТЗ п.11.1).

Пути начинаются с /api/auth/, чтобы отличать их от пользовательских
данных проектов: вход — это единственное место, куда можно ходить
без токена.
"""

from django.urls import path

from . import recovery, two_factor, verification, views

urlpatterns = [
    # Регистрация и вход
    path('register/', views.RegisterView.as_view(), name='register'),
    path('login/', views.LoginView.as_view(), name='login'),
    # Второй шаг входа по TOTP (ТЗ п.7.7.3). Объявлен после login/ —
    # пути не пересекаются, но рядом видно весь сценарий входа.
    path('login/2fa/', two_factor.LoginTwoFactorView.as_view(),
         name='login-2fa'),
    path('refresh/', views.RefreshView.as_view(), name='token-refresh'),
    path('logout/', views.LogoutView.as_view(), name='logout'),

    # Двухфакторная аутентификация: настройка, отключение и состояние.
    # setup/enable принимают и access-токен, и короткий challenge
    # администратора, которому 2FA обязательна.
    path('2fa/', two_factor.TwoFactorStatusView.as_view(),
         name='two-factor-status'),
    path('2fa/setup/', two_factor.SetupTwoFactorView.as_view(),
         name='two-factor-setup'),
    path('2fa/enable/', two_factor.EnableTwoFactorView.as_view(),
         name='two-factor-enable'),
    path('2fa/disable/', two_factor.DisableTwoFactorView.as_view(),
         name='two-factor-disable'),

    # Тикет для скачивания архивов: переход по ссылке не приносит
    # заголовок Authorization, поэтому авторизация едет в query.
    path('download-ticket/', views.DownloadTicketView.as_view(),
         name='download-ticket'),

    # Профиль и согласие на обработку ПДн
    path('me/', views.MeView.as_view(), name='me'),
    path('consent/', views.ConsentView.as_view(), name='consent'),

    # Подтверждение email при регистрации (ТЗ п.9.3). Повторное письмо
    # объявлено раньше основного пути, чтобы 'resend' не разбирался как
    # ключ подтверждения.
    path('confirm-email/resend/',
         verification.ResendConfirmationView.as_view(),
         name='confirm-email-resend'),
    path('confirm-email/',
         verification.ConfirmEmailView.as_view(),
         name='confirm-email'),
    # Восстановление пароля и удаление аккаунта (ТЗ п.13.1).
    path('password-reset/request/',
         recovery.PasswordResetRequestView.as_view(),
         name='password-reset-request'),
    path('password-reset/confirm/',
         recovery.PasswordResetConfirmView.as_view(),
         name='password-reset-confirm'),
    path('me/delete/',
         recovery.AccountDeleteView.as_view(),
         name='account-delete'),
]

