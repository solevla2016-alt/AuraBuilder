/**
 * Экран входа и регистрации (ТЗ п.7.3, п.7.7, п.9.1).
 *
 * Решения, которые видны только в коде:
 *
 * 1. Один экран на два действия. Отдельные страницы «вход» и
 *    «регистрация» заставляли бы держать два маршрута и возвращаться
 *    назад с потерей введённого; здесь переключение простое и не
 *    теряет поля.
 *
 * 2. Поле согласия на обработку персональных данных нельзя
 *    спрятать. Без него регистрация не проходит (152-ФЗ), и это
 *    требование сервера, а не формальность интерфейса.
 *
 * 3. Ошибка входа показывается текстом, а не кодом. Пять неудач под
 *   ряд — это нормальная забывчивость пароля, и показ «429» там, где
 *    человек ошибся в раскладке, выглядит как поломка.
 *
 * 4. В self-hosted вкладка регистрации не показывается, а не просто
 *    отвечает ошибкой: закрытая форма, которую всё равно нельзя
 *    отправить, — это тупик, а не ограничение.
 *
 * 5. Восстановление пароля начинается здесь же. Ссылка из письма ведёт
 *    на отдельный адрес /reset-password/ (его разбирает App), а запрос
 *    письма — это ещё одна вкладка этой формы: уводить человека на
 *    другую страницу ради одного поля значило бы терять введённый
 *    логин.
 *
 * 6. После регистрации с подтверждением email вход не выполняется:
 *    сервер токенов не выдал бы всё равно. Форма переключается на вход
 *    и предлагает повторно отправить письмо, если первое не дошло.
 *    Признак «нужно подтверждение» берётся из ответа регистрации, а не
 *    только из конфигурации: если /api/config/ не успел ответить, экран
 *    всё равно поведёт себя правильно.
 *
 * 7. Повторная отправка письма — отдельный режим с полем email. После
 *    неудачного входа человек часто помнит только логин, а не адрес:
 *    без отдельного поля кнопка «отправить ещё раз» была бы недоступна.
 *    Вход с неподтверждённым адресом сразу открывает этот режим,
 *    отличая причину по коду ответа, а не по тексту сообщения.
 */

import { useState } from 'react';
import { ApiError, api, type LoginResult, type UserProfile } from './api';
import { clearTokens, hasSession } from './api';

type Mode = 'login' | 'register' | 'forgot' | 'resend';

export function AuthScreen({
  onSignedIn,
  registrationOpen = true,
  emailVerificationRequired = false,
}: {
  /**
   * Передаётся профиль, а не пустой сигнал: иначе приложению пришлось
   * бы сразу после входа повторно спрашивать /api/auth/me/, и лишний
   * запрос отдавал бы возможность выиграть гонку с отзывом токена.
   */
  onSignedIn: (user: UserProfile) => void;
  /**
   * Показывать ли регистрацию. По умолчанию открыта: если /api/config/
   * не ответил, лучше показать форму, которую сервер отклонит, чем
   * спрятать единственный способ завести аккаунт в облаке.
   */
  registrationOpen?: boolean;
  /** Показывать ли подсказку про письмо после регистрации. */
  emailVerificationRequired?: boolean;
}) {
  const [mode, setMode] = useState<Mode>('login');
  const [login, setLogin] = useState('');
  const [username, setUsername] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [consent, setConsent] = useState(false);
  const [error, setError] = useState<string | null>(null);
  /** Ответ сервера на запрос письма: одинаковый для любого адреса. */
  const [notice, setNotice] = useState<string | null>(null);
  /** Адрес, на который нужно повторно отправить письмо подтверждения. */
  const [pendingEmail, setPendingEmail] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // Конфигурация приходит после первого рендера. Если в этот момент
  // открыта вкладка регистрации, она должна исчезнуть вместе с формой,
  // а не остаться на экране с уже скрытой кнопкой.
  const effectiveMode: Mode =
    !registrationOpen && mode === 'register' ? 'login' : mode;

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy) return;
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      if (effectiveMode === 'forgot') {
        // Текст ответа показывается как есть: сервер намеренно отвечает
        // одинаково и для существующего адреса, и для неизвестного.
        const answer = await api.requestPasswordReset(email.trim());
        setNotice(answer.detail);
        setBusy(false);
        return;
      }
      if (effectiveMode === 'resend') {
        // Ответ тот же для любого адреса — им нельзя проверить, есть ли
        // такой аккаунт. Показываем его как есть.
        const answer = await api.resendConfirmation(email.trim());
        setNotice(answer.detail);
        setBusy(false);
        return;
      }
      if (effectiveMode === 'login') {
        const result: LoginResult = await api.login(login.trim(), password);
        setPendingEmail(null);
        onSignedIn(result.user);
      } else {
        const created = await api.register({
          username: username.trim(),
          email: email.trim(),
          password,
          consent_pdn: consent,
        });
        if (created.emailVerificationRequired) {
          // Токенов нет: сервер выдаст их только после подтверждения.
          // Переключаемся на вход и оставляем подсказку с кнопкой
          // повторной отправки — пароль уже не нужен.
          setEmail(created.user.email);
          setPendingEmail(created.user.email);
          setLogin(created.user.username);
          setPassword('');
          setMode('login');
          setNotice(
            `Аккаунт создан. Мы отправили письмо со ссылкой на ${created.user.email}. ` +
              'Перейдите по ней, чтобы войти.',
          );
          setBusy(false);
          return;
        }
        // Подтверждение выключено (локальная разработка, self-hosted):
        // аккаунт готов сразу, поэтому входим без лишнего шага.
        const result = await api.login(username.trim(), password);
        setPendingEmail(null);
        onSignedIn(result.user);
      }
    } catch (e) {
      // Неподтверждённый адрес — единственная ошибка входа, после
      // которой имеет смысл открыть форму повторной отправки письма.
      // Причину берём из кода, а не из текста: текст могут поправить.
      if (e instanceof ApiError && e.code === 'email_not_verified') {
        const typed = login.trim();
        if (typed.includes('@')) setEmail(typed);
        setPendingEmail(null);
        setMode('resend');
      }
      setError(authErrorText(e));
      setBusy(false);
    }
  }

  async function resendPending() {
    if (busy || !pendingEmail) return;
    setError(null);
    setBusy(true);
    try {
      const answer = await api.resendConfirmation(pendingEmail.trim());
      setNotice(answer.detail);
    } catch (e) {
      setError(authErrorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth">
      <form className="auth__card" onSubmit={submit} noValidate>
        <div className="auth__brand">
          <span className="auth__mark" aria-hidden="true" />
          <h1>AuraBuilder</h1>
        </div>

        {effectiveMode === 'forgot' || effectiveMode === 'resend' ? (
          <h2 className="auth__heading">
            {effectiveMode === 'forgot'
              ? 'Восстановление пароля'
              : 'Подтверждение email'}
          </h2>
        ) : (
          <div className="auth__tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={effectiveMode === 'login'}
              className={effectiveMode === 'login' ? 'auth__tab is-active' : 'auth__tab'}
              onClick={() => {
                setMode('login');
                setPendingEmail(null);
                setError(null);
                setNotice(null);
              }}
            >
              Вход
            </button>
            {registrationOpen ? (
              <button
                type="button"
                role="tab"
                aria-selected={effectiveMode === 'register'}
                className={effectiveMode === 'register' ? 'auth__tab is-active' : 'auth__tab'}
                onClick={() => {
                  setMode('register');
                  setPendingEmail(null);
                  setError(null);
                  setNotice(null);
                }}
              >
                Регистрация
              </button>
            ) : null}
          </div>
        )}

        {effectiveMode === 'login' ? (
          <label className="auth__field">
            <span className="auth__label">Логин или email</span>
            <input
              className="auth__input"
              name="login"
              autoComplete="username"
              value={login}
              onChange={(e) => setLogin(e.target.value)}
              required
            />
          </label>
        ) : effectiveMode === 'register' ? (
          <>
            <label className="auth__field">
              <span className="auth__label">Логин</span>
              <input
                className="auth__input"
                name="username"
                autoComplete="username"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
              />
            </label>
            <label className="auth__field">
              <span className="auth__label">Email</span>
              <input
                className="auth__input"
                name="email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
              />
              {emailVerificationRequired ? (
                <span className="auth__hint">
                  На этот адрес придёт письмо для подтверждения.
                </span>
              ) : null}
            </label>
          </>
        ) : (
          <label className="auth__field">
            <span className="auth__label">Email</span>
            <input
              className="auth__input"
              name="email"
              type="email"
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
            <span className="auth__hint">
              {effectiveMode === 'resend'
                ? 'Если адрес зарегистрирован и ещё не подтверждён, пришлём новую ссылку.'
                : 'Пришлём ссылку на этот адрес. Он должен совпадать с адресом аккаунта.'}
            </span>
          </label>
        )}

        {effectiveMode === 'forgot' || effectiveMode === 'resend' ? null : (
          <label className="auth__field">
            <span className="auth__label">Пароль</span>
            <input
              className="auth__input"
              name="password"
              type="password"
              autoComplete={effectiveMode === 'login' ? 'current-password' : 'new-password'}
              minLength={effectiveMode === 'register' ? 12 : undefined}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
            {effectiveMode === 'register' ? (
              <span className="auth__hint">Не менее 12 символов</span>
            ) : null}
          </label>
        )}

        {effectiveMode === 'login' ? (
          <>
            <button
              type="button"
              className="auth__link"
              onClick={() => {
                setMode('forgot');
                setPendingEmail(null);
                setError(null);
                setNotice(null);
              }}
            >
              Забыли пароль?
            </button>
            <button
              type="button"
              className="auth__link"
              onClick={() => {
                setMode('resend');
                setPendingEmail(null);
                setError(null);
                setNotice(null);
              }}
            >
              Не пришло письмо с подтверждением?
            </button>
          </>
        ) : null}

        {effectiveMode === 'register' ? (
          <label className="auth__consent">
            <input
              type="checkbox"
              checked={consent}
              onChange={(e) => setConsent(e.target.checked)}
            />
            <span>
              Согласен на обработку персональных данных: имя, email и данные о входе
              хранятся для работы аккаунта и уведомлений о безопасности
            </span>
          </label>
        ) : null}

        {notice ? (
          <p className="auth__notice" role="status">
            {notice}
          </p>
        ) : null}

        {error ? (
          <p className="auth__error" role="alert">
            {error}
          </p>
        ) : null}

        {pendingEmail && effectiveMode === 'login' ? (
          <button
            type="button"
            className="auth__link auth__link--center"
            onClick={resendPending}
            disabled={busy}
          >
            Отправить письмо ещё раз
          </button>
        ) : null}

        <button className="auth__submit" type="submit" disabled={busy}>
          {busy
            ? 'Подождите…'
            : effectiveMode === 'login'
              ? 'Войти'
              : effectiveMode === 'register'
                ? 'Создать аккаунт'
                : effectiveMode === 'resend'
                  ? 'Отправить письмо'
                  : 'Отправить ссылку'}
        </button>

        {effectiveMode === 'forgot' || effectiveMode === 'resend' ? (
          <button
            type="button"
            className="auth__link auth__link--center"
            onClick={() => {
              setMode('login');
              setError(null);
              setNotice(null);
            }}
          >
            Вернуться ко входу
          </button>
        ) : null}
      </form>
    </main>
  );
}

/**
 * Текст ошибки для человека.
 *
 * Коды вроде «429» или «400» пользователю ничего не объясняют, а у
 * сервера этот код нужен для программиста. Сообщение сервера
 * показывается как есть: «Логин уже занят» полезнее обезличенного
 * «Проверьте логин и пароль».
 */
export function authErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Не удалось связаться с сервером.';
  if (error.status === 429) {
    return 'Слишком много попыток. Подождите 10 минут и повторите.';
  }
  // Если сервер вернул осмысленный текст, а не код ответа, —
  // показываем его: он уже сформулирован для пользователя.
  if (error.message && !/^\d+$/.test(error.message)) return error.message;
  if (error.status === 401 || error.status === 400) {
    return 'Проверьте логин и пароль.';
  }
  return `Ошибка ${error.status}. Попробуйте ещё раз.`;
}

/**
 * Нужен ли экран входа прямо сейчас.
 *
 * Вынесено отдельно, чтобы вызывающая сторона не занималась
 * разбором localStorage: это единственное место, где известно,
 * где лежат токены.
 */
export function requiresAuth(): boolean {
  return !hasSession();
}

/** Сброс сессии при истечении токенов. */
export function resetSession(): void {
  clearTokens();
}