import { useCallback, useEffect, useState } from 'react';
import { useTheme } from './ui/useTheme';
import { EditorCanvas } from './ui/EditorCanvas';
import { AuthScreen, requiresAuth } from './ui/AuthScreen';
import { ProjectListScreen } from './ui/ProjectListScreen';
import { DataScreen } from './ui/DataScreen';
import { ComponentsScreen } from './ui/ComponentsScreen';
import { VersionsScreen } from './ui/VersionsScreen';
import { PublishScreen } from './ui/PublishScreen';
import { LogicScreen } from './ui/LogicScreen';
import { AnalyticsScreen } from './ui/AnalyticsScreen';
import { TemplatesScreen } from './ui/TemplatesScreen';
import { ReviewScreen } from './ui/ReviewScreen';
import { WebhooksScreen } from './ui/WebhooksScreen';
import { AcademyScreen } from './ui/AcademyScreen';
import { SubscriptionScreen } from './ui/SubscriptionScreen';
import { AssistantScreen } from './ui/AssistantScreen';
import { ResetPasswordScreen } from './ui/ResetPasswordScreen';
import { ConfirmEmailScreen } from './ui/ConfirmEmailScreen';
import { SecurityScreen } from './ui/SecurityScreen';
import { MembersScreen } from './ui/MembersScreen';
import { Icon } from './ui/icons';
import {
  api,
  clearTokens,
  onSessionExpired,
  type ConfirmEmailResult,
  type PasswordResetResult,
  type PlatformConfig,
  type UserProfile,
} from './ui/api';
import type { Project } from './ui/project';

/**
 * Три состояния приложения, а не маршрутизация через URL.
 *
 * Навигация по хешу съела бы строку, но дала бы один лишний слой
 * состояния: экран списка и редактор — это не страницы сайта, а шаги
 * одного сценария. По той же причине проект не кладётся в адресную
 * строку: ссылку на редактор всё равно нельзя показать другому
 * человеку, пока нет «Открыть по ссылке» (этап командной работы).
 */
type Screen =
  | { name: 'dashboard' }
  | { name: 'editor'; project: Project }
  | { name: 'data'; project: Project }
  | { name: 'components'; project: Project }
  | { name: 'versions'; project: Project }
  | { name: 'publish'; project: Project }
  | { name: 'logic'; project: Project }
  | { name: 'analytics'; project: Project }
  | { name: 'templates'; project: Project }
  | { name: 'review'; project: Project }
  | { name: 'webhooks'; project: Project }
  | { name: 'assistant'; project: Project }
  | { name: 'academy' }
  | { name: 'members'; project: Project }
  | { name: 'security' }
  | { name: 'subscription' };

export function App() {
  const { theme, toggle } = useTheme();
  const [user, setUser] = useState<UserProfile | null>(null);
  const [screen, setScreen] = useState<Screen>({ name: 'dashboard' });
  const [booting, setBooting] = useState(true);
  const [config, setConfig] = useState<PlatformConfig | null>(null);
  // Ссылка из письма — единственный адрес, который приложение разбирает
  // само. Состояние снимается один раз при старте: ключ одноразовый, и
  // после смены пароля адрес очищается, чтобы ссылка не осталась в
  // истории браузера и не открывалась повторно.
  const [resetLink, setResetLink] = useState<{ token: string } | null>(readResetLink);
  // Ссылка подтверждения email (ТЗ п.9.3) устроена так же: путь
  // узнаётся из адресной строки один раз и снимается после действия.
  const [confirmLink, setConfirmLink] = useState<{ token: string } | null>(
    readConfirmLink,
  );
  /**
   * Пояснение на экране входа после перехода по ссылке из письма, когда
   * у аккаунта включена 2FA: сервер токенов не выдал, и человек должен
   * войти паролем и кодом. Сбрасывается при успешном входе.
   */
  const [loginNotice, setLoginNotice] = useState<string | null>(null);

  // Режим сервера нужен экрану входа до появления токена. Ошибка не
  // блокирует вход: если /api/config/ недоступен, показываем облачный
  // вариант — форма, которую сервер отклонит, лучше скрытой формы.
  useEffect(() => {
    api.config().then(setConfig).catch(() => setConfig(null));
  }, []);

  // Профиль запрашивается один раз при старте: без него неизвестно,
  // показывать экран входа или список проектов.
  useEffect(() => {
    if (!requiresAuth()) {
      api
        .me()
        .then(setUser)
        .catch(() => {
          // Токен есть, но сервер его не признал: чистим и просим войти.
          clearTokens();
          setUser(null);
        })
        .finally(() => setBooting(false));
    } else {
      setBooting(false);
    }
  }, []);

  // Истёкший refresh выкидывает на экран входа. Без этого редактор
  // остался бы открытым, а автосохранение тихо падало бы в 401.
  useEffect(
    () =>
      onSessionExpired(() => {
        setUser(null);
        setScreen({ name: 'dashboard' });
      }),
    [],
  );

  const signOut = useCallback(() => {
    void api.logout().finally(() => {
      setUser(null);
      setScreen({ name: 'dashboard' });
    });
  }, []);

  // Пароль сменён. Если у аккаунта нет 2FA, сервер уже выдал токены и
  // профиль. Если 2FA включена, сброс пароля её не обходит: убираем
  // ссылку из истории и отправляем человека на вход с подсказкой.
  const finishReset = useCallback((result: PasswordResetResult) => {
    window.history.replaceState(null, '', '/');
    setResetLink(null);
    if ('twoFactorRequired' in result) {
      setLoginNotice(
        result.detail ??
          'Пароль обновлён. Войдите с новым паролем и кодом из приложения-аутентификатора.',
      );
      return;
    }
    setUser(result);
    setScreen({ name: 'dashboard' });
  }, []);

  const requestNewResetLink = useCallback(() => {
    window.history.replaceState(null, '', '/');
    setResetLink(null);
  }, []);

  // Адрес подтверждён. Без 2FA сервер уже выдал токены; с 2FA —
  // переход по письму не обходит второй фактор, и человек входит
  // обычным путём с кодом. Ключ одноразовый, адрес убираем из истории.
  const finishConfirm = useCallback((result: ConfirmEmailResult) => {
    window.history.replaceState(null, '', '/');
    setConfirmLink(null);
    if ('twoFactorRequired' in result) {
      setLoginNotice(
        result.detail ??
          'Email подтверждён. Войдите с паролем и кодом из приложения-аутентификатора.',
      );
      return;
    }
    setUser(result);
    setScreen({ name: 'dashboard' });
  }, []);

  const leaveConfirm = useCallback(() => {
    window.history.replaceState(null, '', '/');
    setConfirmLink(null);
  }, []);

  return (
    <>
      <button
        type="button"
        className="theme-toggle"
        onClick={toggle}
        aria-label={theme === 'light' ? 'Включить тёмную тему' : 'Включить светлую тему'}
        title={theme === 'light' ? 'Тёмная тема' : 'Светлая тема'}
      >
        <Icon name={theme === 'light' ? 'moon' : 'sun'} />
      </button>

      {resetLink ? (
        <ResetPasswordScreen
          token={resetLink.token}
          onDone={finishReset}
          onRequestNew={requestNewResetLink}
        />
      ) : confirmLink ? (
        <ConfirmEmailScreen
          token={confirmLink.token}
          onDone={finishConfirm}
          onBack={leaveConfirm}
        />
      ) : booting ? null : user === null ? (
        <AuthScreen
          onSignedIn={(profile) => {
            setLoginNotice(null);
            setUser(profile);
          }}
          initialNotice={loginNotice}
          registrationOpen={config?.registrationOpen ?? true}
          emailVerificationRequired={config?.emailVerificationRequired ?? false}
        />
      ) : screen.name === 'dashboard' ? (
        <ProjectListScreen
          user={user}
          onOpen={(project) => setScreen({ name: 'editor', project })}
          onOpenAcademy={() => setScreen({ name: 'academy' })}
          onOpenSubscription={() => setScreen({ name: 'subscription' })}
          onOpenSecurity={() => setScreen({ name: 'security' })}
          onOpenMembers={(project) => setScreen({ name: 'members', project })}
          onSignOut={signOut}
        />
      ) : screen.name === 'security' ? (
        <SecurityScreen
          user={user}
          onBack={() => setScreen({ name: 'dashboard' })}
        />
      ) : screen.name === 'academy' ? (
        <AcademyScreen onBack={() => setScreen({ name: 'dashboard' })} />
      ) : screen.name === 'members' ? (
        <MembersScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'dashboard' })}
        />
      ) : screen.name === 'subscription' ? (
        <SubscriptionScreen onBack={() => setScreen({ name: 'dashboard' })} />
      ) : screen.name === 'data' ? (
        <DataScreen
          projectId={screen.project.id}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'versions' ? (
        <VersionsScreen
          projectId={screen.project.id}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'logic' ? (
        <LogicScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'publish' ? (
        <PublishScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'analytics' ? (
        <AnalyticsScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'templates' ? (
        <TemplatesScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'review' ? (
        <ReviewScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'webhooks' ? (
        <WebhooksScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : screen.name === 'assistant' ? (
        <AssistantScreen
          projectId={screen.project.id}
          projectName={screen.project.name}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
          onOpenSubscription={() => setScreen({ name: 'subscription' })}
        />
      ) : screen.name === 'components' ? (
        <ComponentsScreen
          projectId={screen.project.id}
          onBack={() => setScreen({ name: 'editor', project: screen.project })}
        />
      ) : (
        <EditorCanvas
          project={screen.project}
          onBack={() => setScreen({ name: 'dashboard' })}
          onOpenPublish={() => setScreen({ name: 'publish', project: screen.project })}
          onOpenData={() => setScreen({ name: 'data', project: screen.project })}
          onOpenComponents={() => setScreen({ name: 'components', project: screen.project })}
          onOpenVersions={() => setScreen({ name: 'versions', project: screen.project })}
          onOpenLogic={() => setScreen({ name: 'logic', project: screen.project })}
          onOpenAnalytics={() => setScreen({ name: 'analytics', project: screen.project })}
          onOpenTemplates={() => setScreen({ name: 'templates', project: screen.project })}
          onOpenReview={() => setScreen({ name: 'review', project: screen.project })}
          onOpenWebhooks={() => setScreen({ name: 'webhooks', project: screen.project })}
          onOpenAssistant={() => setScreen({ name: 'assistant', project: screen.project })}
          onSignOut={signOut}
        />
      )}
    </>
  );
}

/**
 * Разбирает адрес ссылки восстановления.
 *
 * Приложение не использует маршрутизацию: экраны — это состояние. Но
 * письмо открывается в новом браузере, где никакого состояния ещё нет,
 * поэтому путь /reset-password/ приходится узнавать из адресной строки.
 * Хвостовой слэш допускается: в письме он есть, а человек мог скопировать
 * адрес без него.
 */
function readResetLink(): { token: string } | null {
  const path = window.location.pathname.replace(/\/+$/, '');
  if (path !== '/reset-password') return null;
  const token = new URLSearchParams(window.location.search).get('token') ?? '';
  return { token };
}

/** Разбирает адрес ссылки подтверждения email так же, как сброса пароля. */
function readConfirmLink(): { token: string } | null {
  const path = window.location.pathname.replace(/\/+$/, '');
  if (path !== '/confirm-email') return null;
  const token = new URLSearchParams(window.location.search).get('token') ?? '';
  return { token };
}