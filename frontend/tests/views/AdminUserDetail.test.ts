/* The admin user page shows a live login lockout and can lift it.
 *
 * Nothing could clear `users.locked_until` short of the user's own successful
 * login - which a lockout prevents - so an admin could only tell them to wait.
 * The page shows "locked until <time>" and an Unlock now button while the lock
 * is in force; the server answers the unlock with the user, so both go away. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({
  getUser: vi.fn(),
  unlockUser: vi.fn(),
  forcePasswordReset: vi.fn(),
  updateUser: vi.fn(),
}));
const empty = { data: { items: [], total: 0, page: 1, page_size: 50 } };
vi.mock('@/api/admin', () => ({
  getUser: (id: number) => api.getUser(id),
  unlockUser: (id: number) => api.unlockUser(id),
  adminListSessions: vi.fn(async () => empty),
  adminListFiles: vi.fn(async () => empty),
  listMailLog: vi.fn(async () => empty),
  adminDeleteFile: vi.fn(),
  adminRevokeSession: vi.fn(),
  adminRevokeUserSessions: vi.fn(),
  changeUserEmail: vi.fn(),
  erasePreflight: vi.fn(),
  eraseUser: vi.fn(),
  erasureReceiptPdf: vi.fn(),
  forcePasswordReset: (id: number) => api.forcePasswordReset(id),
  updateUser: api.updateUser,
}));
vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { id: '7' } }),
  useRouter: () => ({ push: vi.fn() }),
}));

import { useUiStore } from '@/stores/ui';
import AdminUserDetail from '@/views/AdminUserDetail.vue';

function user(lockedUntil: string | null) {
  return {
    id: 7,
    display_name: 'Lou',
    email: 'lou@test.local',
    role: 'employee',
    is_disabled: false,
    requires_2fa: false,
    quota_bytes: null,
    storage_used_bytes: 0,
    created_at: '2026-01-01T00:00:00',
    last_login_at: null,
    has_2fa: false,
    email_verified: true,
    locked_until: lockedUntil,
  };
}

function mountPage() {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(AdminUserDetail, {
    global: {
      plugins: [i18n],
      stubs: {
        RouterLink: { template: '<a><slot /></a>' },
        AdminPageHeader: {
          template: '<header><slot name="title" /><slot /><slot name="actions" /></header>',
        },
        StepUpDialog: true,
      },
    },
  });
}

beforeEach(() => {
  setActivePinia(createPinia());
  api.getUser.mockReset();
  api.unlockUser.mockReset();
  api.forcePasswordReset.mockReset();
});

describe('AdminUserDetail lockout', () => {
  it('shows the lock and an Unlock now button while it is in force', async () => {
    api.getUser.mockResolvedValue({ data: user('2030-01-01T10:00:00') });
    const w = mountPage();
    await flushPromises();
    expect(w.find('[data-testid="locked-pill"]').exists()).toBe(true);
    expect(w.find('[data-testid="unlock-btn"]').text()).toBe(en.admin_user_detail.unlock);
  });

  it('unlocks after a confirm, and the pill and button go', async () => {
    api.getUser.mockResolvedValue({ data: user('2030-01-01T10:00:00') });
    api.unlockUser.mockResolvedValue({ data: user(null) });
    const w = mountPage();
    await flushPromises();
    const ui = useUiStore();
    vi.spyOn(ui, 'confirm').mockResolvedValue(true);
    const toast = vi.spyOn(ui, 'pushToast');

    await w.find('[data-testid="unlock-btn"]').trigger('click');
    await flushPromises();
    expect(api.unlockUser).toHaveBeenCalledWith(7);
    expect(w.find('[data-testid="locked-pill"]').exists()).toBe(false);
    expect(w.find('[data-testid="unlock-btn"]').exists()).toBe(false);
    expect(toast).toHaveBeenCalledWith(en.admin_user_detail.unlocked_toast, 'success');
  });

  it('a declined confirm unlocks nothing', async () => {
    api.getUser.mockResolvedValue({ data: user('2030-01-01T10:00:00') });
    const w = mountPage();
    await flushPromises();
    vi.spyOn(useUiStore(), 'confirm').mockResolvedValue(false);
    await w.find('[data-testid="unlock-btn"]').trigger('click');
    await flushPromises();
    expect(api.unlockUser).not.toHaveBeenCalled();
  });

  it('an account that is not locked shows neither', async () => {
    api.getUser.mockResolvedValue({ data: user(null) });
    const w = mountPage();
    await flushPromises();
    expect(w.find('[data-testid="locked-pill"]').exists()).toBe(false);
    expect(w.find('[data-testid="unlock-btn"]').exists()).toBe(false);
  });
});

// Under the heading "Password reset link" the page showed the bare token: the
// admin had nothing to pass on (found by an e2e chain, 2026-11-21).
describe('AdminUserDetail forced password reset', () => {
  it('shows the link to hand over, not the token inside it', async () => {
    api.getUser.mockResolvedValue({ data: user(null) });
    api.forcePasswordReset.mockResolvedValue({
      data: {
        plaintext_token: 'tok-abc',
        reset_url: 'https://files.example.test/reset-password/tok-abc',
        expires_at: '2030-01-01T10:00:00',
      },
    });
    const w = mountPage();
    await flushPromises();
    vi.spyOn(useUiStore(), 'confirm').mockResolvedValue(true);

    await w
      .findAll('button')
      .find((b) => b.text() === en.admin_user_detail.force_reset)!
      .trigger('click');
    await flushPromises();

    const box = w.find('.reset-box');
    expect(box.text()).toContain(en.admin_user_detail.reset_eyebrow);
    expect(box.find('.token').text()).toBe('https://files.example.test/reset-password/tok-abc');
  });
});

// "Leave blank for unlimited": the field sent '' (a 422) and then a value the
// route took as "unchanged", so blanking a quota silently kept it. The route
// now clears it on an explicit null - which is what this page must send.
describe('AdminUserDetail quota', () => {
  it('a blanked quota is sent as null, and nothing else with it', async () => {
    api.getUser.mockResolvedValue({ data: { ...user(null), quota_bytes: 5_000_000 } });
    api.updateUser.mockReset().mockResolvedValue({ data: {} });
    const w = mountPage();
    await flushPromises();
    const quota = w.findAll('label.fh-field').find((l) => l.text().startsWith(en.admin_user_detail.quota));
    if (!quota) throw new Error('no quota field');
    expect(quota.get<HTMLInputElement>('input').element.value).toBe('5000000');

    await quota.get('input').setValue('');
    await w.get('form.edit-form').trigger('submit');
    await flushPromises();

    expect(api.updateUser).toHaveBeenCalledTimes(1);
    expect(api.updateUser).toHaveBeenCalledWith(7, { quota_bytes: null });
  });
});
