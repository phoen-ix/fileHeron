/* Two error paths on the 2FA page rendered nothing: regenerating recovery
 * codes with a wrong password/code (the active stage had no error element), and
 * a failed status fetch (the page said "Loading..." forever). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const replace = vi.fn();
vi.mock('vue-router', () => ({
  useRoute: () => ({ query: {} }),
  useRouter: () => ({ replace, push: vi.fn() }),
}));
const getStatus = vi.fn();
const regenerateRecoveryCodes = vi.fn();
const beginSetup = vi.fn<() => Promise<unknown>>();
const enable = vi.fn<(p: unknown) => Promise<unknown>>();
vi.mock('@/api/twoFactor', () => ({
  getStatus: () => getStatus(),
  regenerateRecoveryCodes: (p: unknown) => regenerateRecoveryCodes(p),
  beginSetup: () => beginSetup(),
  enable: (p: unknown) => enable(p),
  disable: vi.fn(),
}));

import { useAuthStore } from '@/stores/auth';
import type { MeResponse } from '@/types/api';
import TwoFactorSetup from '@/views/TwoFactorSetup.vue';

const envelope = (code: string, status: number) =>
  Object.assign(new Error(code), { isAxiosError: true, response: { status, data: { code, error: code } } });

function makeWrapper(beforeMount?: () => void) {
  setActivePinia(createPinia());
  beforeMount?.();
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(TwoFactorSetup, { global: { plugins: [i18n], stubs: { RouterLink: true } } });
}

describe('TwoFactorSetup error states', () => {
  beforeEach(() => {
    getStatus.mockReset();
    regenerateRecoveryCodes.mockReset();
  });

  it('a failed status fetch offers a retry instead of loading forever', async () => {
    getStatus.mockRejectedValueOnce(envelope('SERVER_ERROR', 500));
    getStatus.mockResolvedValueOnce({ data: { enabled: true, recovery_codes_remaining: 8 } });
    const w = makeWrapper();
    await flushPromises();
    const alert = w.find('[role="alert"]');
    expect(alert.exists()).toBe(true);
    await alert.find('button').trigger('click');
    await flushPromises();
    expect(w.text()).toContain(en.twofa.active_title);
  });

  it('a refused recovery-code regeneration says why', async () => {
    getStatus.mockResolvedValueOnce({ data: { enabled: true, recovery_codes_remaining: 8 } });
    regenerateRecoveryCodes.mockRejectedValueOnce(envelope('INVALID_TOTP', 401));
    const w = makeWrapper();
    await flushPromises();
    await w.find('#regen-password').setValue('pw');
    await w.find('#regen-code').setValue('123456');
    await w.find('form.manage-form').trigger('submit');
    await flushPromises();
    expect(w.find('[role="alert"]').text()).toBe(en.errors.INVALID_TOTP);
  });
});

const SETUP = { secret_b32: 'JBSWY3DPEHPK3PXP', otpauth_uri: 'otpauth://totp/x', qr_svg: '<svg></svg>' };

async function toQrStep(w: ReturnType<typeof makeWrapper>) {
  await flushPromises();
  if (!w.find('#totp-verify').exists()) {
    await w.find('button.fh-btn').trigger('click');
    await flushPromises();
  }
  await w.find('#totp-verify').setValue('123456');
  await w.find('form.verify-form').trigger('submit');
  await flushPromises();
}

async function confirmPassword(w: ReturnType<typeof makeWrapper>, password: string) {
  await w.find('[data-testid="step-up-password"]').setValue(password);
  await w.find('[data-testid="step-up-dialog"] form').trigger('submit');
  await flushPromises();
}

describe('TwoFactorSetup enrolment asks for the password (step-up)', () => {
  beforeEach(() => {
    getStatus.mockReset();
    beginSetup.mockReset();
    enable.mockReset();
    getStatus.mockResolvedValue({ data: { enabled: false, recovery_codes_remaining: 0 } });
    beginSetup.mockResolvedValue({ data: SETUP });
  });

  it('sends the code with the password from the dialog', async () => {
    enable.mockResolvedValueOnce({ data: { recovery_codes: ['AAAA-BBBB'] } });
    const w = makeWrapper();
    await toQrStep(w);
    expect(enable).not.toHaveBeenCalled();
    expect(w.find('[data-testid="step-up-dialog"]').exists()).toBe(true);
    await confirmPassword(w, 'pw');
    expect(enable).toHaveBeenCalledWith({ code: '123456', password: 'pw' });
    expect(w.find('[data-testid="step-up-dialog"]').exists()).toBe(false);
    expect(w.text()).toContain('AAAA-BBBB');
  });

  it('keeps a wrong password inside the dialog', async () => {
    enable.mockRejectedValueOnce(envelope('INVALID_PASSWORD', 403));
    const w = makeWrapper();
    await toQrStep(w);
    await confirmPassword(w, 'nope');
    const dialog = w.find('[data-testid="step-up-dialog"]');
    expect(dialog.exists()).toBe(true);
    expect(dialog.find('[role="alert"]').text()).toBe(en.errors.INVALID_PASSWORD);
  });

  it('shows a wrong code on the page, beside the code field', async () => {
    enable.mockRejectedValueOnce(envelope('INVALID_TOTP', 401));
    const w = makeWrapper();
    await toQrStep(w);
    await confirmPassword(w, 'pw');
    expect(w.find('[data-testid="step-up-dialog"]').exists()).toBe(false);
    expect(w.find('form.verify-form [role="alert"]').text()).toBe(en.errors.INVALID_TOTP);
  });
});

describe('TwoFactorSetup forced enrolment', () => {
  beforeEach(() => {
    replace.mockReset();
    getStatus.mockReset();
    beginSetup.mockReset();
    enable.mockReset();
    getStatus.mockResolvedValue({ data: { enabled: false, recovery_codes_remaining: 0 } });
    beginSetup.mockResolvedValue({ data: SETUP });
    enable.mockResolvedValue({ data: { recovery_codes: ['AAAA-BBBB'] } });
  });

  it.each([
    [true, '/'],
    [false, null],
  ])('finishing (forced=%s) without ?redirect goes to the landing page only when forced', async (forced, landing) => {
    const w = makeWrapper(() => {
      const auth = useAuthStore();
      auth.user = { role: 'client', requires_2fa: forced, home_page_enabled: true } as MeResponse;
      // /me after enrolment: the policy is satisfied.
      vi.spyOn(auth, 'refreshMe').mockImplementation(() => {
        const me = { ...auth.user, requires_2fa: false } as MeResponse;
        auth.user = me;
        return Promise.resolve(me);
      });
    });
    await toQrStep(w);
    await confirmPassword(w, 'pw');
    await w.find('.codes-confirm input').setValue(true);
    await w.find('.codes-actions button.fh-btn:not(.fh-btn-ghost)').trigger('click');
    await flushPromises();
    if (landing) expect(replace).toHaveBeenCalledWith(landing);
    else expect(replace).not.toHaveBeenCalled();
  });
});
