/* An invitee is registered in the language the page is shown in. The language
 * pick started at English whatever the page said, so a German browser filled
 * in a German form, saved `en`, and every later mail to them was English. */
import { flushPromises, mount } from '@vue/test-utils';
import { AxiosError, type AxiosResponse } from 'axios';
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

  /* The form skips the browser's own checks, so an empty name or a short
   * password went to the server, whose refusal the page could not read:
   * "Something didn't work" (promotion analysis, F-019). */
  async function submitted(name: string, password: string) {
    registerFromInvite.mockClear();
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en, de } });
    const w = mount(RegisterFromInvite, {
      global: { plugins: [i18n], stubs: { AuthCanvas: { template: '<div><slot /></div>' }, PasswordStrength: true } },
    });
    await w.find('#reg-name').setValue(name);
    await w.find('input[type="password"]').setValue(password);
    await w.find('form').trigger('submit');
    await flushPromises();
    return w;
  }

  it('says which field is missing or too short, before anything is sent', async () => {
    const noName = await submitted('   ', 'Invitee-Password-123!');
    expect(noName.text()).toContain(en.register.check_name);
    expect(registerFromInvite).not.toHaveBeenCalled();

    const short = await submitted('Kunde', 'elf-zeichen');
    expect(short.text()).toContain(en.register.check_password);
    expect(short.text()).not.toContain(en.errors.generic);
    expect(registerFromInvite).not.toHaveBeenCalled();
  });

  it('states the 12-character rule beside the field before anything is typed', () => {
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en, de } });
    const w = mount(RegisterFromInvite, {
      global: { plugins: [i18n], stubs: { AuthCanvas: { template: '<div><slot /></div>' }, PasswordStrength: true } },
    });
    expect(w.find('#reg-pw').element.closest('.fh-field')?.textContent).toContain('12');
  });

  it('reads a refusal the server still sends, naming the field and not what was typed', async () => {
    const typed = 'Invitee-Password-123!';
    registerFromInvite.mockRejectedValueOnce(
      new AxiosError('refused', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 422,
        data: {
          detail: [
            {
              type: 'string_too_long',
              loc: ['body', 'display_name'],
              msg: `too long: ${typed}`,
              input: typed,
              ctx: { max_length: 120 },
            },
          ],
        },
      } as AxiosResponse),
    );
    const w = await submitted('Kunde', typed);
    expect(w.text()).toContain('Please check: Display name may have at most 120 characters.');
    expect(w.text()).not.toContain(typed);
  });
});
