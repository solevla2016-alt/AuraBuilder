/**
 * Участники проекта (ТЗ п.11.1).
 *
 * Доступ выдаётся по логину или email: приглашений по ссылке и писем
 * «примите доступ» в этом этапе нет, человек должен уже иметь аккаунт.
 * Поэтому форма сразу говорит, что пользователь не найден, — иначе
 * владелец ждал бы письма, которое никто не отправлял.
 *
 * Роль меняется тем же запросом, что и выдача: сервер делает
 * update_or_create. Отдельная кнопка «изменить» означала бы второй
 * способ сделать то же самое и расхождение в правах.
 *
 * Отзыв доступа не удаляет проекты и страницы: работа принадлежит
 * проекту, а не участнику. Человек просто перестаёт его видеть.
 *
 * Экран открывается из кабинета и только для владельца: сервер отвечает
 * 403 всем остальным, а кнопка, ведущая в отказ, — тупик.
 */

import { useCallback, useEffect, useState } from 'react';
import { ApiError, api, type Member } from './api';
import { Icon } from './icons';
import { ASSIGNABLE_ROLES, DEFAULT_ROLE, roleLabel } from './roles';

export function MembersScreen({
  projectId,
  projectName,
  onBack,
}: {
  projectId: string;
  projectName: string;
  onBack: () => void;
}) {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [login, setLogin] = useState('');
  const [role, setRole] = useState<string>(DEFAULT_ROLE);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [pendingRemove, setPendingRemove] = useState<Member | null>(null);

  const load = useCallback(async () => {
    try {
      setMembers(await api.members(projectId));
      setError(null);
    } catch (e) {
      setError(
        e instanceof ApiError
          ? e.message
          : 'Не удалось загрузить участников.',
      );
      setMembers([]);
    }
  }, [projectId]);

  useEffect(() => {
    void load();
  }, [load]);

  async function add(event: React.FormEvent) {
    event.preventDefault();
    const clean = login.trim();
    if (!clean || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const member = await api.addMember(projectId, clean, role);
      setLogin('');
      setNotice(`Доступ выдан: ${member.username} — ${roleLabel(member.role)}.`);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Не удалось выдать доступ.');
    } finally {
      setBusy(false);
    }
  }

  async function changeRole(member: Member, next: string) {
    if (busy || next === member.role) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.addMember(projectId, member.username, next);
      setNotice(`${member.username}: роль — ${roleLabel(next)}.`);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Не удалось изменить роль.');
    } finally {
      setBusy(false);
    }
  }

  async function remove(member: Member) {
    if (busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await api.removeMember(projectId, member.user);
      setPendingRemove(null);
      setNotice(`Доступ ${member.username} отозван.`);
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Не удалось отозвать доступ.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="data members">
      <header className="data__top">
        <button type="button" className="btn btn--ghost" onClick={onBack}>
          <Icon name="back" />
          <span>К проектам</span>
        </button>
        <h1 className="data__title">Участники проекта</h1>
      </header>

      <p className="data__hint">Проект «{projectName}»</p>

      {error ? (
        <p className="data__error" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? (
        <p className="members__ok" role="status">
          {notice}
        </p>
      ) : null}

      <section className="data__panel">
        <h2 className="data__panel-title">Добавить участника</h2>
        <p className="props__note">
          Нужен логин или email существующего аккаунта: приглашение по
          ссылке появится отдельным этапом. Повторная выдача меняет роль,
          второй записи не будет.
        </p>
        <form className="members__form" onSubmit={add}>
          <input
            className="prop__input"
            placeholder="Логин или email"
            aria-label="Логин или email участника"
            value={login}
            maxLength={254}
            onChange={(e) => setLogin(e.target.value)}
          />
          <select
            className="prop__input"
            aria-label="Роль нового участника"
            value={role}
            onChange={(e) => setRole(e.target.value)}
          >
            {ASSIGNABLE_ROLES.map((value) => (
              <option key={value} value={value}>
                {roleLabel(value)}
              </option>
            ))}
          </select>
          <button
            type="submit"
            className="btn btn--primary"
            disabled={busy || !login.trim()}
          >
            Выдать доступ
          </button>
        </form>
      </section>

      <section className="data__panel">
        <h2 className="data__panel-title">Кто имеет доступ</h2>
        <p className="props__note">
          Владельца изменить нельзя: он назначается при создании проекта.
          Отзыв доступа не удаляет проекты и страницы — человек просто
          перестаёт их видеть.
        </p>

        {members === null ? (
          <p className="data__hint">Загружаем участников…</p>
        ) : members.length === 0 ? (
          <p className="data__hint">Участников пока нет.</p>
        ) : (
          <ul className="members__list">
            {members.map((member) => (
              <li key={member.user} className="members__row">
                <div className="members__person">
                  <span className="members__name">{member.username}</span>
                  <span className="members__meta">
                    {member.email || 'email не указан'}
                  </span>
                </div>

                {member.role === 'owner' ? (
                  <span className="members__owner">{roleLabel(member.role)}</span>
                ) : (
                  <select
                    className="prop__input"
                    aria-label={`Роль участника ${member.username}`}
                    value={member.role}
                    disabled={busy}
                    onChange={(e) => void changeRole(member, e.target.value)}
                  >
                    {ASSIGNABLE_ROLES.map((value) => (
                      <option key={value} value={value}>
                        {roleLabel(value)}
                      </option>
                    ))}
                  </select>
                )}

                {member.role === 'owner' ? (
                  <span aria-hidden="true" />
                ) : (
                  <button
                    type="button"
                    className="btn btn--ghost"
                    disabled={busy}
                    onClick={() => setPendingRemove(member)}
                    title={`Отозвать доступ у ${member.username}`}
                  >
                    <Icon name="close" size={14} />
                    <span>Отозвать</span>
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {pendingRemove ? (
        <div
          className="modal"
          role="dialog"
          aria-modal="true"
          aria-labelledby="member-remove-title"
        >
          <div className="modal__card">
            <h2 id="member-remove-title" className="modal__title">
              Отозвать доступ?
            </h2>
            <p className="modal__text">
              {pendingRemove.username} сразу перестанет видеть проект
              «{projectName}». Проекты и страницы останутся на месте:
              работа принадлежит проекту, а не участнику. Вернуть доступ
              можно этой же формой.
            </p>
            <div className="modal__actions">
              <button
                type="button"
                className="btn btn--ghost"
                onClick={() => setPendingRemove(null)}
              >
                Отмена
              </button>
              <button
                type="button"
                className="btn btn--primary"
                disabled={busy}
                onClick={() => void remove(pendingRemove)}
              >
                Отозвать
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </main>
  );
}
