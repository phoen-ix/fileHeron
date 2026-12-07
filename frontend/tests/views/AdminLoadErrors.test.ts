/* A settings page whose GET failed must not offer its form. The form rendered
 * its defaults with a live Save under a generic error, and a Save wrote them
 * over the real settings: on the 2FA page a failed group list was enough to
 * remove enforcement for every role. Elsewhere the error was rendered INSIDE a
 * form that only shows once loaded, so the page stayed blank
 * (audit 2026-12, F3-04). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

type Answer = Promise<{ data: unknown }>;
const api = vi.hoisted(() => ({
  getTwofaPolicy: vi.fn<() => Answer>(),
  updateTwofaPolicy: vi.fn<(p: unknown) => Answer>(),
  getFilePreviewSettings: vi.fn<() => Answer>(),
  updateFilePreviewSettings: vi.fn<(p: unknown) => Answer>(),
  getSiteSettings: vi.fn<() => Answer>(),
  updateSiteSettings: vi.fn<(p: unknown) => Answer>(),
}));
const listGroups = vi.hoisted(() => vi.fn<() => Answer>());
vi.mock('@/api/admin', () => api);
vi.mock('@/api/groups', () => ({ listGroups }));
vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ refreshMe: () => Promise.resolve(), user: null }) }));
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast: vi.fn() }) }));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }));

import FilePreviewSection from '@/components/admin/FilePreviewSection.vue';
import SiteUrlSection from '@/components/admin/SiteUrlSection.vue';
import AdminSettingsTwofa from '@/views/AdminSettingsTwofa.vue';

const SOURCES = import.meta.glob<string>(['/src/views/Admin*.vue', '/src/components/admin/*.vue'], {
  query: '?raw',
  import: 'default',
  eager: true,
});

function mountIt(component: Parameters<typeof mount>[0]) {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(component, { global: { plugins: [i18n], stubs: { AdminPageHeader: true } } });
}

/** An axios-shaped HTTP failure. */
function httpError(status: number, data: unknown = { error: 'Bad Gateway', code: 'HTTP_502' }) {
  return Object.assign(new Error(`HTTP ${String(status)}`), {
    isAxiosError: true,
    response: { status, data, headers: {}, statusText: '', config: {} },
  });
}

beforeEach(() => {
  [...Object.values(api), listGroups].forEach((f) => {
    f.mockReset();
  });
});

describe('a failed load offers no form', () => {
  it('2FA enforcement: the policy loaded but the group list failed', async () => {
    api.getTwofaPolicy.mockResolvedValue({
      data: {
        required_roles: ['admin', 'employee'],
        required_group_ids: [],
        required_groups: [],
        is_kv_overridden: true,
        passkey_signin: false,
      },
    });
    listGroups.mockRejectedValue(httpError(502));
    const w = mountIt(AdminSettingsTwofa);
    await flushPromises();

    expect(w.find('[role="alert"]').exists()).toBe(true);
    expect(w.find('form').exists()).toBe(false);
    expect(w.findAll('button').filter((b) => b.text() === en.common.save)).toHaveLength(0);
    expect(api.updateTwofaPolicy).not.toHaveBeenCalled();
  });

  it('a useSettingsSection section shows the error in the form’s place', async () => {
    api.getFilePreviewSettings.mockRejectedValue(httpError(502));
    const w = mountIt(FilePreviewSection);
    await flushPromises();

    expect(w.find('[role="alert"]').exists()).toBe(true);
    expect(w.find('form').exists()).toBe(false);
  });

  it('the site URL section shows its load error instead of nothing', async () => {
    api.getSiteSettings.mockRejectedValue(httpError(502));
    const w = mountIt(SiteUrlSection);
    await flushPromises();

    expect(w.find('[role="alert"]').exists()).toBe(true);
    expect(w.find('form').exists()).toBe(false);
  });
});

// B6-14: the server refuses a path, query, fragment, user:password or bad port
// with a pydantic 422, which has no error code, so the page said only
// "something went wrong".
it('the site URL section says why the server refused the address', async () => {
  api.getSiteSettings.mockResolvedValue({
    data: {
      site_url: 'https://files.example.com',
      has_db_override: true,
      env_app_url: 'https://env',
      site_timezone: 'UTC',
    },
  });
  api.updateSiteSettings.mockRejectedValue(
    httpError(422, { detail: [{ loc: ['body', 'site_url'], msg: 'Value error, ...', type: 'value_error' }] }),
  );
  const w = mountIt(SiteUrlSection);
  await flushPromises();
  await w.find('input[type="url"]').setValue('https://files.example.com/admin/settings');
  await w.find('form').trigger('submit');
  await flushPromises();

  expect(w.find('[role="alert"]').text()).toBe(en.admin_site_url.refused);
});

/* Every admin settings form, not just the ones above: a `v-if="loading"`
 * chain that offers a form must first offer the load error, and every
 * SettingsSectionForm gets its section's load error. */
describe('every admin form waits for a successful load', () => {
  it('no loading line is followed by a form before the load error', () => {
    const offenders: string[] = [];
    for (const [path, text] of Object.entries(SOURCES)) {
      const lines = text.split('\n');
      lines.forEach((line, i) => {
        const m = /^(\s*)<\w+ v-if="loading"/.exec(line);
        if (!m) return;
        const branches: string[] = [];
        for (const next of lines.slice(i + 1)) {
          if (next.trim() === '') continue;
          if (!next.startsWith(`${m[1]}<`) || !/ v-else(-if)?\b/.test(next)) break;
          branches.push(next.trim());
        }
        const formAt = branches.findIndex((b) => b.startsWith('<form'));
        if (formAt === -1) return;
        if (!branches.slice(0, formAt).some((b) => b.includes('v-else-if="loadError"'))) {
          offenders.push(`${path}:${String(i + 1)}`);
        }
      });
    }
    expect(offenders).toEqual([]);
  });

  it('every SettingsSectionForm is given its section’s load error', () => {
    const users = Object.entries(SOURCES).filter(([, text]) => text.includes('<SettingsSectionForm'));
    expect(users.length).toBeGreaterThan(0);
    const missing = users.filter(([, text]) => !text.includes(':load-error="loadError"')).map(([path]) => path);
    expect(missing).toEqual([]);
  });
});
