/**
 * Подтверждение email по ссылке из письма (ТЗ п.9.3).
 *
 * Ссылка ведёт на /confirm-email/?token=…, поэтому экран открывается по
 * адресу, а не по кнопке: письмо часто открывают в браузере, где ещё
 * нет ни токенов, ни состояния приложения.
 *
 * Подтверждение запускается только нажатием кнопки, а не при загрузке
 * страницы. Почтовые сканеры и превью открывают ссылки сами; если бы
 * ключ тратился при открытии, письмо сгорало бы до того, как человек
 * его увидел. По той же причине ключ не проверяется отдельным запросом
 * до нажатия: ошибку сервера показываем после явного действия.
 */

import { useState } from 'react';
import { api, type ConfirmEmailResult } from './api';
import { authErrorText } from './AuthScreen';

export function ConfirmEmailScreen({
  token,
  onDone,
  onBack,
}: {
  /** Ключ из адресной строки. Пустая строка — ссылка без ключа. */
  token: string;
  /**
   * Сервер подтвердил адрес. Обычно уже с токенами и профилем; если у
   * аккаунта включена 2FA — только просьбу войти с кодом, чтобы
   * переход по письму не обходил второй фактор.
   */
  onDone: (result: ConfirmEmailResult) => void;
  /** Уйти на экран входа, не подтверждая адрес. */
  onBack: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function confirm(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !token) return;
    setError(null);
    setBusy(true);
    try {
      onDone(await api.confirmEmail(token));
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
            В адресе нет ключа подтверждения. Ссылку из письма нужно
            открывать целиком: при копировании её легко обрезать.
          </p>
          <button className="auth__submit" type="button" onClick={onBack}>
            Ко входу
          </button>
        </section>
      </main>
    );
  }

  return (
    <main className="auth">
      <form className="auth__card" onSubmit={confirm} noValidate>
        <div className="auth__brand">
          <span className="auth__mark" aria-hidden="true" />
          <h1>AuraBuilder</h1>
        </div>

        <h2 className="auth__heading">Подтверждение email</h2>
        <p className="auth__text">
          Нажмите кнопку, чтобы подтвердить адрес и войти. Ссылка
          одноразовая и действует 24 часа.
        </p>

        {error ? (
          <p className="auth__error" role="alert">
            {error}
          </p>
        ) : null}

        <button className="auth__submit" type="submit" disabled={busy}>
          {busy ? 'Подождите…' : 'Подтвердить адрес'}
        </button>

        <button
          type="button"
          className="auth__link auth__link--center"
          onClick={onBack}
        >
          Вернуться ко входу
        </button>
      </form>
    </main>
  );
}
