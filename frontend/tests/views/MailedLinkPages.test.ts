/* A page reached from a mailed link acts on a click, never on load: a mail
 * link scanner renders the page seconds after the mail goes out, and whatever
 * the page does when it mounts, the scanner has done for the recipient
 * (composables/useMailedLinkAction.ts). */
import { flushPromises, mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

import { click } from '../helpers/user';

const verifyEmail = vi.fn(async (_p: { token: string }) => ({ data: { ok: true } }));
const confirmEmailChange = vi.fn(async (_p: { token: string }) => ({
  data: {
    ok: true,
    applied: true,
    pending_side: null,
    oidc_reset: false,
    set_password_required: false,
  },
}));
const cancelEmailChange = vi.fn(async (_p: { token: string }) => ({ data: { ok: true } }));

vi.mock('@/api/auth', () => ({
  verifyEmail: (p: { token: string }) => verifyEmail(p),
  confirmEmailChange: (p: { token: string }) => confirmEmailChange(p),
  cancelEmailChange: (p: { token: string }) => cancelEmailChange(p),
}));
vi.mock('vue-router', () => ({ useRoute: () => ({ params: { token: 'tok-1' } }) }));

import CancelEmailChange from '@/views/CancelEmailChange.vue';
import ConfirmEmailChange from '@/views/ConfirmEmailChange.vue';
import EmailVerify from '@/views/EmailVerify.vue';

function show(view: object) {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(view, {
    attachTo: document.body,
    global: {
      plugins: [i18n],
      stubs: { RouterLink: true, AuthCanvas: { template: '<div><slot /></div>' } },
    },
  });
}

const ACT = '[data-testid="mailed-link-act"]';

describe.each([
  ['EmailVerify', EmailVerify, verifyEmail, en.verify.ready_title, en.verify.ok_title],
  [
    'ConfirmEmailChange',
    ConfirmEmailChange,
    confirmEmailChange,
    en.confirm_email_change.ready_title,
    en.confirm_email_change.ok_title,
  ],
  [
    'CancelEmailChange',
    CancelEmailChange,
    cancelEmailChange,
    en.cancel_email_change.ready_title,
    en.cancel_email_change.ok_title,
  ],
])('%s', (_name, view, call, readyTitle, doneTitle) => {
  beforeEach(() => {
    verifyEmail.mockClear();
    confirmEmailChange.mockClear();
    cancelEmailChange.mockClear();
  });

  it('does nothing when the page loads', async () => {
    const w = show(view);
    await flushPromises();
    expect(call).not.toHaveBeenCalled();
    expect(w.get('h1').text()).toBe(readyTitle);
    w.unmount();
  });

  it('acts once, on the click, with the token from the link', async () => {
    const w = show(view);
    await flushPromises();
    await click(w.get(ACT).element);
    await flushPromises();
    expect(call).toHaveBeenCalledTimes(1);
    expect(call).toHaveBeenCalledWith({ token: 'tok-1' });
    expect(w.get('h1').text()).toBe(doneTitle);
    // Nothing left to press a second time.
    expect(w.find(ACT).exists()).toBe(false);
    w.unmount();
  });
});

describe('ConfirmEmailChange when the other address has not confirmed yet', () => {
  it('says one step is done instead of "changed"', async () => {
    confirmEmailChange.mockResolvedValueOnce({
      data: {
        ok: true,
        applied: false,
        pending_side: 'old',
        oidc_reset: false,
        set_password_required: false,
      },
    } as never);
    const w = show(ConfirmEmailChange);
    await flushPromises();
    await click(w.get(ACT).element);
    await flushPromises();
    expect(w.get('h1').text()).toBe(en.confirm_email_change.pending_title);
    w.unmount();
  });
});
