/**
 * Подписи ролей проекта (ТЗ п.11.1).
 *
 * Один словарь на кабинет и экран участников: разойдясь, они показали бы
 * одну роль двумя разными словами, и человек не понял бы, что это одно
 * и то же право.
 */
export const ROLE_LABELS: Record<string, string> = {
  owner: 'Владелец',
  admin: 'Администратор',
  editor: 'Редактор',
  dev: 'Разработчик',
  viewer: 'Наблюдатель',
};

/**
 * Роли, которые владелец может выдать через участников.
 *
 * Владельца здесь нет: он назначается при создании проекта. Второй
 * владелец сломал бы удаление и биллинг (у проекта оказалось бы два
 * ответственных или ни одного).
 */
export const ASSIGNABLE_ROLES = ['admin', 'editor', 'dev', 'viewer'] as const;

export type AssignableRole = (typeof ASSIGNABLE_ROLES)[number];

/** Роль по умолчанию для нового участника: самая частая. */
export const DEFAULT_ROLE: AssignableRole = 'editor';

/** Подпись роли; неизвестную роль показываем как есть, а не пустотой. */
export function roleLabel(role: string): string {
  return ROLE_LABELS[role] ?? role;
}
