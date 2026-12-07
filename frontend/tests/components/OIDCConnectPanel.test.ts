/* Connect sends the browser to the address connect/start returns, which comes
 * from the identity provider's discovery document. A `javascript:` address
 * assigned to location.href runs in this origin - with the refresh cookie a
 * POST away - so only an http(s) address is followed. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({ startConnect: vi.fn() }));
vi.mock('@/api/oidcConnect', () => ({
  getOIDCLink: vi.fn(() => Promise.resolve({ data: { link: null } })),
  startConnect: api.startConnect,
  disconnectOIDC: vi.fn(),
}));
vi.mock('@/api/oidc', () => ({
  getPublicConfig: vi.fn(() =>
    Promise.resolve({ data: { providers: [{ id: 'p1', name: 'Corp SSO', preset: 'generic' }] } }),
  ),
}));
vi.mock('vue-router', () => ({
  useRoute: () => ({ path: '/account', query: {} }),
  useRouter: () => ({ replace: vi.fn() }),
}));

import OIDCConnectPanel from '@/components/OIDCConnectPanel.vue';

const nav = { href: '' };

async function clickConnect() {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(OIDCConnectPanel, { global: { plugins: [i18n] } });
  await flushPromises();
  await w.get('.oidc-row button').trigger('click');
  await flushPromises();
  return w;
}

async function confirmPassword(w: Awaited<ReturnType<typeof clickConnect>>, password: string) {
  await w.get('[data-testid="step-up-password"]').setValue(password);
  await w.get('[data-testid="step-up-dialog"] form').trigger('submit');
  await flushPromises();
}

async function connectTo(redirectUrl: string) {
  api.startConnect.mockResolvedValue({ data: { redirect_url: redirectUrl } });
  const w = await clickConnect();
  await confirmPassword(w, 'pw');
  return w;
}

beforeEach(() => {
  setActivePinia(createPinia());
  api.startConnect.mockReset();
  nav.href = '';
  vi.stubGlobal('location', nav);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('OIDCConnectPanel - Connect', () => {
  it('goes to the identity provider at an https address', async () => {
    const url = 'https://idp.example.test/authorize?response_type=code&state=s';
    await connectTo(url);
    expect(api.startConnect).toHaveBeenCalledWith('p1', 'pw');
    expect(nav.href).toBe(url);
  });

  it.each([
    'javascript:fetch("/api/auth/refresh")//?response_type=code',
    ' JavaScript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'not a url',
  ])('does not follow %s, and says the provider is misconfigured', async (url) => {
    const w = await connectTo(url);
    expect(api.startConnect).toHaveBeenCalledWith('p1', 'pw');
    expect(nav.href).toBe('');
    expect(w.get('[role="alert"]').text()).toBe(en.errors.OIDC_BAD_DISCOVERY);
  });
});

describe('OIDCConnectPanel - Connect asks for the password (step-up)', () => {
  it('starts nothing until the password is confirmed', async () => {
    const w = await clickConnect();
    expect(api.startConnect).not.toHaveBeenCalled();
    expect(w.find('[data-testid="step-up-dialog"]').exists()).toBe(true);
  });

  it('keeps a wrong password inside the dialog and does not navigate', async () => {
    api.startConnect.mockRejectedValueOnce(
      Object.assign(new Error('x'), {
        isAxiosError: true,
        response: { status: 403, data: { code: 'INVALID_PASSWORD', error: 'x' } },
      }),
    );
    const w = await clickConnect();
    await confirmPassword(w, 'nope');
    expect(nav.href).toBe('');
    const dialog = w.get('[data-testid="step-up-dialog"]');
    expect(dialog.get('[role="alert"]').text()).toBe(en.errors.INVALID_PASSWORD);
  });
});
