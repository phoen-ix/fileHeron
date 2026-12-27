/* The invitation form says how long the link is valid - the admin's setting,
 * no longer a fixed "24h" in the help text - and, where no mail server is set
 * up, that no mail will leave. On a fresh install the first invitation was
 * created, toasted as "sent" and reached nobody (promotion analysis, F-025,
 * F-010). The real page over a stand-in server; the form is opened and
 * submitted the way an admin does it. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({
  inviteUser: vi.fn<(p: unknown) => Promise<unknown>>(),
  getInviteInfo: vi.fn<() => Promise<unknown>>(),
}));
vi.mock('@/api/admin', () => ({
  listUsers: vi.fn(() => Promise.resolve({ data: { items: [], total: 0 } })),
  listInvites: vi.fn(() => Promise.resolve({ data: { items: [] } })),
  activateInvite: vi.fn(),
  regenerateInvite: vi.fn(),
  resendInvite: vi.fn(),
  revokeInvite: vi.fn(),
  createUserDirect: vi.fn(),
}));
vi.mock('@/api/account', () => ({
  inviteUser: (p: unknown) => api.inviteUser(p),
  getInviteInfo: () => api.getInviteInfo(),
}));
vi.mock('@/api/groups', () => ({ listRecipientTargetGroups: vi.fn(() => Promise.resolve({ data: { items: [] } })) }));
vi.mock('vue-router', () => ({
  useRouter: () => ({ push: vi.fn() }),
  useRoute: () => ({ name: 'admin-users' }),
}));

import AdminUsers from '@/views/AdminUsers.vue';
import { useUiStore } from '@/stores/ui';

async function openForm(info: { valid_hours: number; sends_mail: boolean } | 'unknown') {
  if (info === 'unknown') api.getInviteInfo.mockRejectedValue(new Error('offline'));
  else api.getInviteInfo.mockResolvedValue({ data: info });
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminUsers, {
    attachTo: document.body,
    global: {
      plugins: [i18n],
      stubs: { AdminPageHeader: { template: '<header><slot name="actions" /></header>' } },
    },
  });
  await flushPromises();
  const open = w.findAll('button').find((b) => b.text().startsWith(en.admin_users.invite_button));
  if (!open) throw new Error('the page does not offer "Invite user"');
  await open.trigger('click');
  await flushPromises();
  return w;
}

const help = (w: Awaited<ReturnType<typeof openForm>>) => w.get('[data-testid="invite-email-help"]').text();

beforeEach(() => {
  setActivePinia(createPinia());
  document.body.innerHTML = '';
  api.inviteUser.mockReset();
  api.getInviteInfo.mockReset();
  api.inviteUser.mockResolvedValue({ data: { ok: true, email: 'ada@example.com', expires_at: '2030-01-08T09:00:00' } });
});

describe('AdminUsers - the invitation form', () => {
  it('says how long the link is valid, in days when the setting is whole days', async () => {
    expect(help(await openForm({ valid_hours: 168, sends_mail: true }))).toBe(
      "We'll send a single-use invite link. It is valid for 7 days.",
    );
    expect(help(await openForm({ valid_hours: 24, sends_mail: true }))).toContain('It is valid for 1 day.');
    expect(help(await openForm({ valid_hours: 36, sends_mail: true }))).toContain('It is valid for 36 hours.');
  });

  it('claims no validity it does not know', async () => {
    const w = await openForm('unknown');
    expect(help(w)).toBe("We'll send a single-use invite link.");
    expect(w.find('[data-testid="invite-no-mail"]').exists()).toBe(false);
  });

  it('says before sending that no mail will leave, and does not toast "sent" afterwards', async () => {
    const w = await openForm({ valid_hours: 168, sends_mail: false });
    const note = w.get('[data-testid="invite-no-mail"]');
    expect(note.text()).toBe(en.admin_users.invite_no_mail);
    expect(note.text()).toContain(en.admin_users.invites.action.copy_link);

    await w.get('input[type="email"]').setValue('ada@example.com');
    await w.get('input[maxlength="120"]').setValue('Ada');
    await w.get('form').trigger('submit');
    await flushPromises();
    expect(api.inviteUser).toHaveBeenCalledTimes(1);
    const toasts = useUiStore().toasts.map((x) => [x.tone, x.text]);
    expect(toasts).toHaveLength(1);
    expect(toasts[0][0]).toBe('warn');
    expect(toasts[0][1]).toContain('No mail was sent');
    expect(toasts[0][1]).not.toContain('Invite sent');
  });

  it('with a mail server the form has no warning and the toast says sent', async () => {
    const w = await openForm({ valid_hours: 168, sends_mail: true });
    expect(w.find('[data-testid="invite-no-mail"]').exists()).toBe(false);
    await w.get('input[type="email"]').setValue('ada@example.com');
    await w.get('input[maxlength="120"]').setValue('Ada');
    await w.get('form').trigger('submit');
    await flushPromises();
    const toasts = useUiStore().toasts.map((x) => [x.tone, x.text]);
    expect(toasts).toEqual([['success', expect.stringContaining('Invite sent to ada@example.com')]]);
  });

  it('creating the account directly sends no invitation, so it carries no mail warning', async () => {
    const w = await openForm({ valid_hours: 168, sends_mail: false });
    const direct = w
      .findAll('label')
      .find((label) => label.text().includes(en.admin_users.invite_create_direct))
      ?.find('input[type="checkbox"]');
    if (!direct) throw new Error('the form does not offer "Create the account now"');
    await direct.setValue(true);
    expect(w.find('[data-testid="invite-no-mail"]').exists()).toBe(false);
    expect(help(w)).toBe(en.admin_users.invite_email_help_direct);
  });
});
