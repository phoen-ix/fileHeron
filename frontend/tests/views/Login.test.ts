/* The login page reads three things off its URL: `?redirect=`, `?oidc_error=`
 * and - since the second-factor interstitial sends it - `?expired=1`. The last
 * one was sent for as long as the interstitial existed and never read, so a
 * user whose five-minute pending token lapsed landed on a bare form with no
 * explanation. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const replace = vi.fn(async () => {});
const push = vi.fn(async () => {});
let query: Record<string, string> = {};
vi.mock('vue-router', () => ({
  useRoute: () => ({ query, path: '/login' }),
  useRouter: () => ({ replace, push }),
}));
vi.mock('@/api/client', async (importActual) => ({
  ...(await importActual<typeof import('@/api/client')>()),
  refreshSession: vi.fn(async () => 'unavailable'),
  setAccessToken: vi.fn(),
  setOnAuthLost: vi.fn(),
}));

import { useAuthStore } from '@/stores/auth';
import Login from '@/views/Login.vue';

function makeWrapper() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(Login, { global: { plugins: [i18n], stubs: { RouterLink: true } } });
}

describe('Login', () => {
  beforeEach(() => {
    replace.mockClear();
    push.mockClear();
    query = {};
  });

  it('explains an expired second-factor step and cleans the URL', async () => {
    query = { expired: '1' };
    const w = makeWrapper();
    await flushPromises();

    expect(w.find('[role="alert"]').text()).toContain('second-factor step expired');
    expect(replace).toHaveBeenCalledWith({ path: '/login', query: {} });
  });

  it('still translates a failed SSO callback', async () => {
    query = { oidc_error: 'OIDC_NO_ACCOUNT' };
    const w = makeWrapper();
    await flushPromises();

    expect(w.find('[role="alert"]').text()).toBe(en.errors.OIDC_NO_ACCOUNT);
    expect(replace).toHaveBeenCalledWith({ path: '/login', query: {} });
  });

  it('shows no alert on a plain visit', async () => {
    const w = makeWrapper();
    await flushPromises();
    expect(w.find('[role="alert"]').exists()).toBe(false);
    expect(replace).not.toHaveBeenCalled();
  });

  /* The form skips the browser's own checks, so an empty or mistyped field went
   * to the server, whose refusal the page could not read: "Something didn't
   * work" (promotion analysis, F-019). */
  it.each([
    ['', 'LongCorrectHorse123!', en.login.check_email],
    ['not-an-address', 'LongCorrectHorse123!', en.login.check_email_shape],
    ['anna@example.org', '', en.login.check_password],
  ])('says what is wrong with the fields before anything is sent (%#)', async (address, pw, said) => {
    const w = makeWrapper();
    await flushPromises();
    const login = vi.spyOn(useAuthStore(), 'login').mockResolvedValue(undefined as never);
    await w.get('#login-email').setValue(address);
    await w.get('input[type="password"]').setValue(pw);
    await w.get('form').trigger('submit');
    await flushPromises();
    expect(w.get('[role="alert"]').text()).toBe(said);
    expect(login).not.toHaveBeenCalled();
  });

  it('signs in when both fields are filled', async () => {
    const w = makeWrapper();
    await flushPromises();
    const login = vi.spyOn(useAuthStore(), 'login').mockResolvedValue(undefined as never);
    await w.get('#login-email').setValue('  anna@example.org ');
    await w.get('input[type="password"]').setValue('LongCorrectHorse123!');
    await w.get('form').trigger('submit');
    await flushPromises();
    expect(login).toHaveBeenCalledTimes(1);
    expect(w.find('[role="alert"]').exists()).toBe(false);
  });
});
