/**
 * Новый пароль по ссылке из письма (ТЗ п.13.1).
 *
 * Ссылка ведёт на /reset-password/?token=…, поэтому экран открывается
 * по адресу, а не по кнопке: письмо должно работать в новом браузере,
 * где ещё нет ни токенов, ни состояния приложения.
 *
 * Ключ не проверяется до отправки формы. Отдельный запрос «действителен
 * ли ключ» позволил бы перебирать ключи без смены пароля и выдавал бы
 * разницу между истёкшим и использованным ключом ещё до того, как
 * человек что-то ввёл. Ошибку сервера показываем после отправки — она
 * уже сформулирована для человека.
 *
 * Пароль подтверждается вторым полем здесь, а не на сервере: сервер не
 * должен получать два пароля и решать, какой из них настоящий. Совпадение
 * — свойство формы, а не правило безопасности.
 */

import { useState } from 'react';
import { api, type PasswordResetResult } from './api';
import { authErrorText } from './AuthScreen';

export function ResetPasswordScreen({
  token,
  onDone,
  onRequestNew,
}: {
  /** Ключ из адресной строки. Пустая строка — ссылка без ключа. */
  token: string;
  /**
   * Вызывается после смены пароля. Обычно сервер уже выдал токены и
   * присылает профиль; если у аккаунта включена 2FA — только просьбу
   * войти с кодом, потому что сброс пароля не обходит второй фактор.
   */
  onDone: (result: PasswordResetResult) => void;
  /** Уйти на экран входа, чтобы запросить новую ссылку. */
  onRequestNew: () => void;
}) {
  const [password, setPassword] = useState('');
  const [repeat, setRepeat] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !token) return;
    setError(null);

    // Проверка до запроса: сервер всё равно отклонил бы несовпадение,
    // но одноразовый ключ при этом уже был бы потрачен.
    if (password !== repeat) {
      setError('Пароли не совпадают.');
      return;
    }

    setBusy(true);
    try {
      onDone(await api.confirmPasswordReset(token, password));
    } catch (e) {
      setError(authErrorText(e));
      setBusy(false);
    }
  }

  if (!token) {
    return (
      <main className="auth">
        <section className="auth__card">
          <div className="auth__brand">
            <span className="auth__mark" aria-hidden="true" />
            <h1>AuraBuilder</h1>
          </div>
          <h2 className="auth__heading">Ссылка неполная</h2>
          <p className="auth__text">
            В адресе нет ключа восстановления. Ссылку из письма нужно
            открывать целиком: при копировании её легко обрезать.
          </p>
          <button className="auth__submit" type="button" onClick={onRequestNew}>
            Запросить новую ссылку
          </button>
        </section>
      </main>
    );
  }

  return (
    <main className="auth">
      <form className="auth__card" onSubmit={submit} noValidate>
        <div className="auth__brand">
          <span className="auth__mark" aria-hidden="true" />
          <h1>AuraBuilder</h1>
        </div>

        <h2 className="auth__heading">Новый пароль</h2>
        <p className="auth__text">
          Ссылка одноразовая и действует 60 минут. После смены пароля
          все прежние входы закроются.
        </p>

        <label className="auth__field">
          <span className="auth__label">Новый пароль</span>
          <input
            className="auth__input"
            name="password"
            type="password"
            autoComplete="new-password"
            minLength={12}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
          <span className="auth__hint">Не менее 12 символов</span>
        </label>

        <label className="auth__field">
          <span className="auth__label">Повторите пароль</span>
          <input
            className="auth__input"
            name="repeat"
            type="password"
            autoComplete="new-password"
            minLength={12}
            value={repeat}
            onChange={(e) => setRepeat(e.target.value)}
            required
          />
        </label>

        {error ? (
          <p className="auth__error" role="alert">
            {error}
          </p>
        ) : null}

        <button className="auth__submit" type="submit" disabled={busy}>
          {busy ? 'Подождите…' : 'Сохранить пароль'}
        </button>

        <button
          type="button"
          className="auth__link auth__link--center"
          onClick={onRequestNew}
        >
          Ссылка не подходит? Запросить новую
        </button>
      </form>
    </main>
  );
}
