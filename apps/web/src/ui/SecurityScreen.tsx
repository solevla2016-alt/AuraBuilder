/**
 * Защита аккаунта: второй фактор входа по TOTP (ТЗ п.7.7.3).
 *
 * Почему отдельный экран, а не строка в кабинете: настройка 2FA — это
 * последовательность с секретом, проверочным кодом и резервными кодами,
 * которые показываются один раз. В кабинете она превратилась бы в
 * несколько форм, конкурирующих со списком проектов за внимание.
 *
 * Подключение разделено на два шага намеренно: ключ показывается до
 * подтверждения кодом, и только принятый код включает защиту. Иначе
 * опечатка при вводе ключа в приложение заперла бы человека снаружи.
 *
 * Резервные коды показываются один раз и до входа не скрываются: в базе
 * хранятся только их хэши, и после закрытия экрана восстановить коды
 * нельзя — их можно лишь перевыпустить отключением и повторным
 * включением 2FA.
 */

import { useCallback, useEffect, useState } from 'react';
import {
  ApiError,
  api,
  type TwoFactorSetup,
  type TwoFactorStatus,
  type UserProfile,
} from './api';
import { Icon } from './icons';

function message(error: unknown, fallback: string): string {
  return error instanceof ApiError ? error.message : fallback;
}

export function SecurityScreen({
  user,
  onBack,
}: {
  user: UserProfile;
  onBack: () => void;
}) {
  const [status, setStatus] = useState<TwoFactorStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  /** Начатая настройка: ключ и otpauth-ссылка до проверки первым кодом. */
  const [setup, setSetup] = useState<TwoFactorSetup | null>(null);
  /** Коды восстановления, показанные один раз после включения. */
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);

  const [enableCode, setEnableCode] = useState('');
  const [disablePassword, setDisablePassword] = useState('');
  const [disableCode, setDisableCode] = useState('');

  const load = useCallback(async () => {
    try {
      setStatus(await api.twoFactorStatus());
      setError(null);
    } catch (e) {
      setError(message(e, 'Не удалось загрузить состояние защиты.'));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function startSetup() {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    setRecoveryCodes(null);
    try {
      setSetup(await api.startTwoFactorSetup());
      setEnableCode('');
    } catch (e) {
      setError(message(e, 'Не удалось начать настройку 2FA.'));
    } finally {
      setBusy(false);
    }
  }

  async function enable(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !enableCode.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const result = await api.enableTwoFactor(enableCode.trim());
      setSetup(null);
      setEnableCode('');
      setRecoveryCodes(result.recoveryCodes);
      setNotice(result.detail);
      await load();
    } catch (e) {
      setError(message(e, 'Не удалось включить 2FA.'));
    } finally {
      setBusy(false);
    }
  }

  async function disable(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !disablePassword || !disableCode.trim()) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const result = await api.disableTwoFactor(
        disablePassword,
        disableCode.trim(),
      );
      setDisablePassword('');
      setDisableCode('');
      setRecoveryCodes(null);
      setNotice(result.detail);
      await load();
    } catch (e) {
      setError(message(e, 'Не удалось отключить 2FA.'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="dash">
      <header className="dash__top">
        <div className="dash__brand">
          <button
            type="button"
            className="btn btn--ghost"
            onClick={onBack}
            aria-label="Вернуться к проектам"
          >
            <Icon name="back" />
          </button>
          <div>
            <span className="dash__title">Безопасность</span>
            <p className="dash__user">{user.email || user.username}</p>
          </div>
        </div>
      </header>

      <section className="billing">
        {error ? (
          <p className="dash__error" role="alert">
            {error}
          </p>
        ) : null}

        {notice ? (
          <p className="auth__notice" role="status">
            {notice}
          </p>
        ) : null}

        {status === null ? (
          <p className="dash__hint">Загружаем состояние защиты…</p>
        ) : recoveryCodes ? (
          <section className="billing__panel security__panel">
            <h2>Резервные коды</h2>
            <p>
              Сохраните коды в надёжном месте. Каждый код работает один раз
              и заменяет код из приложения, если телефон потеряется. Сервер
              больше не покажет их: в базе остались только хэши.
            </p>
            <ul className="auth__codes security__codes">
              {recoveryCodes.map((value) => (
                <li key={value}>
                  <code>{value}</code>
                </li>
              ))}
            </ul>
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => setRecoveryCodes(null)}
            >
              Я сохранил коды
            </button>
          </section>
        ) : setup ? (
          <section className="billing__panel security__panel">
            <h2>Подключение приложения-аутентификатора</h2>
            <p>
              Добавьте ключ в Яндекс Ключ, Google Authenticator или другое
              совместимое приложение. Можно ввести ключ вручную или открыть
              ссылку на устройстве, где установлено приложение.
            </p>
            <div className="security__secret">
              <span className="auth__label">Ключ для ручного ввода</span>
              <code className="auth__secret">{formatSecret(setup.secret)}</code>
            </div>
            <a className="auth__link" href={setup.otpauthUri}>
              Открыть в приложении
            </a>
            <form className="security__form" onSubmit={enable} noValidate>
              <label className="auth__field">
                <span className="auth__label">
                  Код из приложения
                </span>
                <input
                  className="auth__input"
                  name="code"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={enableCode}
                  onChange={(e) => setEnableCode(e.target.value)}
                  required
                />
              </label>
              <div className="security__actions">
                <button
                  type="submit"
                  className="btn btn--primary"
                  disabled={busy}
                >
                  {busy ? 'Проверяем…' : 'Включить 2FA'}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost"
                  onClick={() => {
                    setSetup(null);
                    setEnableCode('');
                    setError(null);
                  }}
                  disabled={busy}
                >
                  Отмена
                </button>
              </div>
            </form>
          </section>
        ) : !status.enabled ? (
          <section className="billing__panel security__panel">
            <h2>Двухфакторная аутентификация выключена</h2>
            <p>
              Второй фактор — код из приложения-аутентификатора на телефоне.
              Даже если пароль украдут, войти без кода не получится. Код
              работает офлайн и не зависит от SMS.
            </p>
            {status.required ? (
              <p className="security__warning" role="alert">
                Для администратора платформы второй фактор обязателен.
              </p>
            ) : null}
            <button
              type="button"
              className="btn btn--primary"
              onClick={() => void startSetup()}
              disabled={busy}
            >
              {busy ? 'Подождите…' : 'Настроить 2FA'}
            </button>
          </section>
        ) : (
          <section className="billing__panel security__panel">
            <h2>Двухфакторная аутентификация включена</h2>
            <p>
              При входе после пароля сервер спросит код из
              приложения-аутентификатора или резервный код. Осталось
              резервных кодов: {status.recoveryCodesLeft}.
            </p>
            <form className="security__form" onSubmit={disable} noValidate>
              <label className="auth__field">
                <span className="auth__label">Пароль</span>
                <input
                  className="auth__input"
                  name="password"
                  type="password"
                  autoComplete="current-password"
                  value={disablePassword}
                  onChange={(e) => setDisablePassword(e.target.value)}
                  required
                />
              </label>
              <label className="auth__field">
                <span className="auth__label">
                  Код из приложения или резервный код
                </span>
                <input
                  className="auth__input"
                  name="code"
                  inputMode="text"
                  autoComplete="one-time-code"
                  value={disableCode}
                  onChange={(e) => setDisableCode(e.target.value)}
                  required
                />
              </label>
              <p className="auth__hint">
                Отключение требует и пароля, и действующего кода: если пароль
                украден, второй фактор всё равно не даст снять защиту.
              </p>
              <div className="security__actions">
                <button
                  type="submit"
                  className="btn btn--ghost"
                  disabled={busy}
                >
                  {busy ? 'Подождите…' : 'Отключить 2FA'}
                </button>
              </div>
            </form>
          </section>
        )}
      </section>
    </main>
  );
}

/** Ключ TOTP группами по четыре символа: так его легче переписать. */
function formatSecret(secret: string): string {
  return secret.replace(/(.{4})/g, '$1 ').trim();
}
