import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const SETTINGS = {
  enabled: false,
  check_mode: 'auto',
  use_smtp_credentials: false,
  host: 'imap.example.com',
  port: 993,
  user: 'bot',
  is_password_set: true,
  tls_mode: 'implicit',
  mailbox: 'INBOX',
  post_fetch_action: 'mark_read',
  move_folder: 'fileHeron/Processed',
  notify_mode: 'off',
  last_poll_at: null,
  last_success_at: null,
};

const getImapSettings = vi.fn(async () => ({ data: SETTINGS }));
const updateImapSettings = vi.fn(async (p: unknown) => ({ data: { ...SETTINGS, ...(p as object) } }));
const testImap = vi.fn(async (_p?: unknown) => ({
  data: { ok: true, error: null, hint: null, folders: ['INBOX', 'Sent'] },
}));
const fetchInboxNow = vi.fn(async () => ({ data: { ok: true, skipped: null, error: null, fetched: 0, ingested: 0 } }));

vi.mock('@/api/admin', () => ({
  getImapSettings: () => getImapSettings(),
  updateImapSettings: (p: unknown) => updateImapSettings(p),
  testImap: (p: unknown) => testImap(p),
  fetchInboxNow: () => fetchInboxNow(),
}));

const pushToast = vi.fn();
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast }) }));

import AdminSettingsImap from '@/views/AdminSettingsImap.vue';

function makeWrapper() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(AdminSettingsImap, {
    global: {
      plugins: [i18n],
      stubs: {
        RouterLink: { template: '<a><slot /></a>' },
        AdminPageHeader: { template: '<header><slot name="title" /><slot /><slot name="actions" /></header>' },
      },
    },
  });
}

describe('AdminSettingsImap', () => {
  beforeEach(() => {
    getImapSettings.mockClear();
    updateImapSettings.mockClear();
    testImap.mockClear();
    pushToast.mockClear();
  });

  it('loads and renders the saved host + password-set hint', async () => {
    const w = makeWrapper();
    await flushPromises();
    expect(getImapSettings).toHaveBeenCalled();
    expect((w.find('input[type="text"]').element as HTMLInputElement).value).toBe('imap.example.com');
    expect(w.text()).toContain('A password is saved');
  });

  it('Save keeps the password (sends null) when it was not typed', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.find('form').trigger('submit');
    await flushPromises();
    expect(updateImapSettings).toHaveBeenCalled();
    expect(updateImapSettings.mock.calls[0][0]).toMatchObject({ password: null });
    expect(pushToast).toHaveBeenCalled();
  });

  it('shows username/password when NOT reusing the SMTP account', async () => {
    // SETTINGS has use_smtp_credentials: false.
    const w = makeWrapper();
    await flushPromises();
    expect(w.find('input[type="password"]').exists()).toBe(true);
  });

  it('hides username/password and shows the SMTP login when reusing', async () => {
    getImapSettings.mockResolvedValueOnce({
      data: { ...SETTINGS, use_smtp_credentials: true, user: 'bot@example.com' },
    });
    const w = makeWrapper();
    await flushPromises();
    expect(w.find('input[type="password"]').exists()).toBe(false);
    expect(w.text()).toContain('bot@example.com');
  });

  it('Test connection shows the folder list', async () => {
    const w = makeWrapper();
    await flushPromises();
    const testBtn = w.findAll('button').find((b) => b.text() === 'Test connection')!;
    await testBtn.trigger('click');
    await flushPromises();
    expect(testImap).toHaveBeenCalled();
    expect(w.text()).toContain('Connection OK');
    expect(w.text()).toContain('INBOX, Sent');
  });

  it('asks for the password in a dialog when the server refuses, then retries with it', async () => {
    testImap.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 403, data: { code: 'STEP_UP_REQUIRED', error: 'nope' } },
    });
    const w = makeWrapper();
    await flushPromises();
    const testBtn = w.findAll('button').find((b) => b.text() === 'Test connection')!;
    await testBtn.trigger('click');
    await flushPromises();
    const dialog = w.find('[data-testid="step-up-dialog"]');
    expect(dialog.exists()).toBe(true);
    expect(dialog.text()).toContain('Confirm your password');

    await w.find('[data-testid="step-up-password"]').setValue('my-own-password');
    await w.find('[data-testid="step-up-dialog"] form').trigger('submit');
    await flushPromises();
    const calls = testImap.mock.calls;
    expect((calls[calls.length - 1][0] as Record<string, unknown>).confirm_password).toBe('my-own-password');
    expect(w.find('[data-testid="step-up-dialog"]').exists()).toBe(false);
    expect(w.text()).toContain('Connection OK');
  });
});
