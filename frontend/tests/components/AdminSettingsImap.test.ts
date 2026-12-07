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

function makeWrapper(attach = false) {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(AdminSettingsImap, {
    ...(attach ? { attachTo: document.body } : {}),
    global: {
      plugins: [i18n],
      stubs: {
        RouterLink: { template: '<a><slot /></a>' },
        AdminPageHeader: { template: '<header><slot name="title" /><slot /><slot name="actions" /></header>' },
      },
    },
  });
}

type Wrapper = ReturnType<typeof makeWrapper>;

function field(w: Wrapper, label: string) {
  const found = w.findAll('label').find((l) => l.find('.fh-field-label, .mode-name').text() === label);
  if (!found) throw new Error(`no "${label}" field`);
  return found.get('input');
}

const refusal = (status: number, code: string, error: string) => ({
  isAxiosError: true,
  response: { status, data: { code, error } },
});
const PASSWORD_REQUIRED = refusal(
  422,
  'MAIL_PASSWORD_REQUIRED',
  'Enter the password again to send it to another server or over a less secure connection.',
);
const STEP_UP_REQUIRED = refusal(
  403,
  'STEP_UP_REQUIRED',
  'Confirm with your password to use the saved mail password with another server or a less secure connection.',
);

describe('AdminSettingsImap', () => {
  beforeEach(() => {
    getImapSettings.mockClear();
    updateImapSettings.mockReset(); // back to the stand-in above, queued answers dropped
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

  // A save that would send the stored SMTP password ("use my outgoing email
  // login") to another server, or over a weaker connection, needs the admin's
  // OWN password (403 STEP_UP_REQUIRED), as the Test button does: the box stays
  // ticked - it used to be unticked on a 422, which forced the inbox onto a
  // login of its own - and the save is sent again with that password.
  describe('reusing the outgoing login elsewhere', () => {
    const reusing = () =>
      getImapSettings.mockResolvedValueOnce({
        data: { ...SETTINGS, use_smtp_credentials: true, user: 'postmaster@example.com' },
      });
    const dialog = (w: Wrapper) => w.find('[data-testid="step-up-dialog"]');

    async function saveElsewhere(w: Wrapper) {
      await field(w, en.admin_imap.host).setValue('imap.elsewhere.example');
      await w.find('form').trigger('submit');
      await flushPromises();
    }
    async function confirmWith(w: Wrapper, password: string) {
      await w.get('[data-testid="step-up-password"]').setValue(password);
      await w.get('[data-testid="step-up-dialog"] form').trigger('submit');
      await flushPromises();
    }

    it("asks for the admin's own password, then saves with it", async () => {
      reusing();
      updateImapSettings.mockRejectedValueOnce(STEP_UP_REQUIRED);
      const w = makeWrapper(true);
      await flushPromises();
      await saveElsewhere(w);

      expect(updateImapSettings.mock.calls[0][0]).not.toHaveProperty('confirm_password');
      expect(dialog(w).exists()).toBe(true);
      expect(dialog(w).text()).toContain(en.errors.STEP_UP_REQUIRED);
      expect((field(w, en.admin_imap.use_smtp).element as HTMLInputElement).checked).toBe(true);
      expect(w.find('form.policy-form > [role="alert"]').exists()).toBe(false);

      await confirmWith(w, 'my-own-password');
      expect(updateImapSettings).toHaveBeenCalledTimes(2);
      expect(updateImapSettings).toHaveBeenLastCalledWith(
        expect.objectContaining({
          host: 'imap.elsewhere.example',
          use_smtp_credentials: true,
          password: null,
          confirm_password: 'my-own-password',
        }),
      );
      expect(dialog(w).exists()).toBe(false);
      expect(pushToast).toHaveBeenCalledWith(en.admin_imap.saved_toast, 'success');

      // The password was for that save only.
      await w.find('form').trigger('submit');
      await flushPromises();
      expect(updateImapSettings.mock.calls[2][0]).not.toHaveProperty('confirm_password');
      w.unmount();
    });

    it('a wrong password is said in the dialog, which stays open', async () => {
      reusing();
      updateImapSettings
        .mockRejectedValueOnce(STEP_UP_REQUIRED)
        .mockRejectedValueOnce(refusal(403, 'INVALID_PASSWORD', 'Password incorrect.'));
      const w = makeWrapper(true);
      await flushPromises();
      await saveElsewhere(w);
      await confirmWith(w, 'not-my-password');

      expect(dialog(w).exists()).toBe(true);
      expect(dialog(w).get('[role="alert"]').text()).toBe(en.errors.INVALID_PASSWORD);
      expect(w.find('form.policy-form > [role="alert"]').exists()).toBe(false);
      expect(pushToast).not.toHaveBeenCalledWith(en.admin_imap.saved_toast, 'success');
      w.unmount();
    });
  });

  it('on MAIL_PASSWORD_REQUIRED with a login of its own, takes the admin to the password', async () => {
    updateImapSettings.mockRejectedValueOnce(PASSWORD_REQUIRED);
    const w = makeWrapper(true);
    await flushPromises();
    await field(w, en.admin_imap.host).setValue('imap.elsewhere.example');
    await w.find('form').trigger('submit');
    await flushPromises();

    expect(updateImapSettings).toHaveBeenCalledWith(expect.objectContaining({ password: null }));
    expect(w.get('[role="alert"]').text()).toBe(en.errors.MAIL_PASSWORD_REQUIRED);
    expect(document.activeElement).toBe(field(w, en.admin_imap.password).element);
    w.unmount();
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
    // The dialog sat inside the settings form, so confirming it submitted that
    // form too: a test saved whatever was on the page.
    expect(updateImapSettings).not.toHaveBeenCalled();
  });
});
