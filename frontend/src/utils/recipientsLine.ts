import type { FileRecipientsBrief } from '@/types/api';

type Translate = (key: string, named?: Record<string, unknown>) => string;

/** "Anna (Client), Team (group), +2 more" in the reader's language. The server
 *  used to send this line worded in English, role code included. */
export function recipientsLine(t: Translate, r: FileRecipientsBrief): string {
  const parts: string[] = [];
  if (r.user_name !== null) {
    const role = r.user_role === null ? '' : t(`account.role.${r.user_role}`);
    parts.push(t('recipients_line.person', { name: r.user_name, role }));
  }
  if (r.group_name !== null) parts.push(t('recipients_line.group', { name: r.group_name }));
  if (r.more > 0) parts.push(t('recipients_line.more', { n: r.more }));
  return parts.join(', ') || t('recipients_line.none');
}
