/* The first-admin wizard is anonymous until an admin exists, so install.sh
 * prints /setup?token=... and the backend refuses the wizard without it when
 * SETUP_TOKEN is set. The token must reach the POST, leave the address bar, and
 * be askable by hand when the operator arrives without it. */
import { flushPromises, mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const replace = vi.fn(async () => {});
const push = vi.fn(async () => {});
let query: Record<string, string> = {};
vi.mock('vue-router', () => ({
  useRoute: () => ({ query, path: '/setup' }),
  useRouter: () => ({ replace, push }),
}));

let tokenRequired = true;
const completeSetup = vi.fn(async (_payload: Record<string, unknown>) => ({
  data: { user_id: 1, email: 'a@b.test' },
}));
vi.mock('@/api/setup', async (original) => ({
  // The feature list is the real one: the wizard renders what the API offers.
  ...(await original<typeof import('@/api/setup')>()),
  getSetupStatus: vi.fn(async () => ({ data: { required: true, token_required: tokenRequired } })),
  completeSetup: (payload: Record<string, unknown>) => completeSetup(payload),
}));

const login = vi.fn(async () => {});
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ login, setupRequired: true }),
}));

import Setup from '@/views/Setup.vue';

function makeWrapper() {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(Setup, { global: { plugins: [i18n], stubs: { AuthCanvas: { template: '<div><slot /></div>' } } } });
}

async function fillAndSubmit(w: ReturnType<typeof makeWrapper>) {
  const inputs = w.findAll('input');
  await inputs[0].setValue('a@b.test');
  await inputs[1].setValue('Admin');
  await inputs[2].setValue('AdminPassword123!');
  await inputs[3].setValue('AdminPassword123!');
  await w.find('form').trigger('submit');
  await flushPromises();
}

describe('Setup', () => {
  beforeEach(() => {
    replace.mockClear();
    completeSetup.mockClear();
    query = {};
    tokenRequired = true;
  });

  it('sends the token from the URL and drops it from the address bar', async () => {
    query = { token: 'tok-123' };
    const w = makeWrapper();
    await flushPromises();

    expect(replace).toHaveBeenCalledWith({ query: {} });
    expect(w.text()).not.toContain(en.setup.token_label);
    await fillAndSubmit(w);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({ setup_token: 'tok-123' });
  });

  it('asks for the token when the server wants one and the URL had none', async () => {
    const w = makeWrapper();
    await flushPromises();
    expect(w.text()).toContain(en.setup.token_label);
  });

  it('shows no token field when the server does not want one', async () => {
    tokenRequired = false;
    const w = makeWrapper();
    await flushPromises();
    expect(w.text()).not.toContain(en.setup.token_label);
    await fillAndSubmit(w);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({ setup_token: null });
  });

  /* What a fresh install lacked from its first minute: the company's name (every
   * mail to its clients was signed "fileHeron"), its time zone (every time was
   * UTC) and a word about the optional features, which ship switched off
   * (promotion analysis, D-013 and F-004). */
  it("asks for the company name and offers the browser's time zone", async () => {
    tokenRequired = false;
    const w = makeWrapper();
    await flushPromises();
    const zone = w.get<HTMLInputElement>('[data-testid="setup-timezone"]');
    expect(zone.element.value).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone);
    await w.get('[data-testid="setup-company"]').setValue('  Muster GmbH ');
    await zone.setValue('Europe/Vienna');
    await fillAndSubmit(w);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({
      company_name: 'Muster GmbH',
      timezone: 'Europe/Vienna',
      features: [],
    });
  });

  it('leads the new admin to the Overview, which says what is still to do', async () => {
    tokenRequired = false;
    push.mockClear();
    const w = makeWrapper();
    await flushPromises();
    await fillAndSubmit(w);
    expect(login).toHaveBeenCalled();
    expect(push).toHaveBeenCalledWith({ name: 'admin-overview' });
  });

  /* Every account started without a storage limit, so one client could fill
   * the disk. The wizard offers 5 GB per client; 0 means none (D-006). */
  it('offers a storage limit of 5 GB per client and sends what the admin leaves or types', async () => {
    tokenRequired = false;
    const w = makeWrapper();
    await flushPromises();
    const quota = w.get<HTMLInputElement>('[data-testid="setup-client-quota"]');
    expect(quota.element.value).toBe('5');
    await fillAndSubmit(w);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({ client_quota_gb: 5 });

    completeSetup.mockClear();
    const again = makeWrapper();
    await flushPromises();
    await again.get('[data-testid="setup-client-quota"]').setValue('0');
    await fillAndSubmit(again);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({ client_quota_gb: 0 });
  });

  it('sends no name and no zone when both are left empty', async () => {
    tokenRequired = false;
    const w = makeWrapper();
    await flushPromises();
    await w.get('[data-testid="setup-timezone"]').setValue('');
    await fillAndSubmit(w);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({ company_name: null, timezone: null });
  });

  it('explains each optional feature, ticks none, and sends the ones chosen', async () => {
    tokenRequired = false;
    const w = makeWrapper();
    await flushPromises();
    const offered = ['secrets', 'external_recipients', 'share_approval', 'passkey_signin'] as const;
    for (const feature of offered) {
      const box = w.get<HTMLInputElement>(`[data-testid="setup-feature-${feature}"]`);
      expect(box.element.checked).toBe(false);
      const row = box.element.closest('label')?.textContent ?? '';
      expect(row).toContain(en.setup.feature[feature].label);
      expect(row).toContain(en.setup.feature[feature].help);
      expect(en.setup.feature[feature].help.length).toBeGreaterThan(60);
    }
    await w.get('[data-testid="setup-feature-secrets"]').setValue(true);
    await w.get('[data-testid="setup-feature-share_approval"]').setValue(true);
    await fillAndSubmit(w);
    expect(completeSetup.mock.calls[0][0]).toMatchObject({ features: ['secrets', 'share_approval'] });
  });
});
