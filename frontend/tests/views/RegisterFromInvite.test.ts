/* An invitee is registered in the language the page is shown in. The language
 * pick started at English whatever the page said, so a German browser filled
 * in a German form, saved `en`, and every later mail to them was English. */
import { flushPromises, mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import { describe, expect, it, vi } from 'vitest';

import de from '@/i18n/locales/de.json';
import en from '@/i18n/locales/en.json';

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: { token: 'inv-1' }, query: {} }),
  useRouter: () => ({ push: vi.fn(() => Promise.resolve()) }),
}));

const registerFromInvite = vi.fn((_payload: Record<string, unknown>) => Promise.resolve());
vi.mock('@/stores/auth', () => ({
  useAuthStore: () => ({ registerFromInvite }),
}));

import RegisterFromInvite from '@/views/RegisterFromInvite.vue';

async function register(shown: 'en' | 'de') {
  registerFromInvite.mockClear();
  const i18n = createI18n({ legacy: false, locale: shown, fallbackLocale: 'en', messages: { en, de } });
  const w = mount(RegisterFromInvite, {
    global: { plugins: [i18n], stubs: { AuthCanvas: { template: '<div><slot /></div>' }, PasswordStrength: true } },
  });
  await w.find('#reg-name').setValue('Kunde');
  await w.find('input[type="password"]').setValue('Invitee-Password-123!');
  await w.find('form').trigger('submit');
  await flushPromises();
  return registerFromInvite.mock.calls.at(0)?.[0];
}

describe('RegisterFromInvite', () => {
  it.each(['de', 'en'] as const)('saves the language the page is shown in (%s)', async (shown) => {
    expect((await register(shown))?.locale).toBe(shown);
  });
});
