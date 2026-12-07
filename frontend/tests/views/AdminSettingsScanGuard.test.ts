/* `scan_guard.max_new_blocks_per_min` is a runtime tunable that the page
 * loaded and sent back unchanged with no control for it, and the advanced page
 * leaves the scan guard's keys to this one: no admin could change it
 * (audit 2026-12, F3-15). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

import { click, type } from '../helpers/user';

const SETTINGS = {
  enabled: true,
  signal_probe_path: true,
  signal_api_404: false,
  signal_auth_failure: false,
  escalation: true,
  network_escalation: false,
  watchlist: true,
  notify_mode: 'off',
  allowlist: '',
  extra_paths: '',
  ignore_paths: '',
  threshold: 3,
  auth_threshold: 15,
  window_sec: 3600,
  block_minutes: 60,
  max_block_minutes: 1440,
  min_distinct_paths: 15,
  network_threshold: 3,
  network_lookback_hours: 168,
  max_new_blocks_per_min: 60,
  network_prefix_v6: 64,
  active_ip_blocks: 0,
  active_network_blocks: 0,
};

const api = vi.hoisted(() => ({ getScanGuardSettings: vi.fn(), updateScanGuardSettings: vi.fn() }));
vi.mock('@/api/admin', () => api);
const pushToast = vi.hoisted(() => vi.fn());
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast }) }));

import AdminSettingsScanGuard from '@/views/AdminSettingsScanGuard.vue';

const mounted: { unmount: () => void }[] = [];
type Page = Awaited<ReturnType<typeof mountPage>>;

async function mountPage() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminSettingsScanGuard, {
    attachTo: document.body,
    global: { plugins: [i18n], stubs: { RouterLink: true } },
  });
  mounted.push(w);
  await flushPromises();
  return w;
}

function field(w: Page, label: string) {
  const row = w.findAll('label.num-field').find((l) => l.find('span').text() === label);
  if (!row) throw new Error(`no field ${label}`);
  return row.find('input');
}

beforeEach(() => {
  api.getScanGuardSettings.mockReset();
  api.updateScanGuardSettings.mockReset();
  pushToast.mockReset();
  api.getScanGuardSettings.mockResolvedValue({ data: SETTINGS });
  api.updateScanGuardSettings.mockImplementation((body: Record<string, unknown>) =>
    Promise.resolve({ data: { ...SETTINGS, ...body } }),
  );
});

afterEach(() => {
  mounted.splice(0).forEach((w) => {
    w.unmount();
  });
});

describe('the new-block ceiling', () => {
  it('is shown with the stored value', async () => {
    const w = await mountPage();
    const input = field(w, en.admin_scan_guard.max_new_blocks_label);
    expect((input.element as HTMLInputElement).value).toBe('60');
  });

  it('saves the edited value', async () => {
    const w = await mountPage();
    await type(field(w, en.admin_scan_guard.max_new_blocks_label), '250');
    await click(w.get('button[type="submit"]').element);
    await flushPromises();

    expect(api.updateScanGuardSettings).toHaveBeenCalledTimes(1);
    expect(api.updateScanGuardSettings.mock.calls[0][0]).toMatchObject({ max_new_blocks_per_min: 250 });
    expect(pushToast).toHaveBeenCalledWith(en.admin_scan_guard.saved_toast, 'success');
  });
});
