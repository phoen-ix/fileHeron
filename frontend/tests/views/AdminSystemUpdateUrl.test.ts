/* Saving another update-check URL switches automatic updates off on the server
 * (B7-03): releases from a feed the admin has just pointed elsewhere must not
 * install themselves. The page kept showing them on until a reload - both the
 * Automatic updates section and the line on the update card. Mounted with the
 * real UpdatesSection and AutoUpdateSection over a stand-in server. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';

import en from '@/i18n/locales/en.json';

const server = vi.hoisted(() => ({ autoUpdates: true, apiUrl: 'https://api.github.com/repos/o/r/releases' }));
const api = vi.hoisted(() => ({
  updateUpdatesSettings: vi.fn(),
  getAutoUpdateSettings: vi.fn(),
  getUpdaterStatus: vi.fn(),
}));

const systemStatus = {
  live: {
    checked_at: null,
    db: { status: 'ok', error_type: null },
    redis: { status: 'ok', error_type: null },
    av: { status: 'ok', error_type: null },
    worker: { status: 'ok', error_type: null, last_seen: null },
  },
  crons: [],
  recent_failures: [],
  email_undeliverable_24h: 0,
  version: {
    running: 'v1.0.0',
    sha: 'abc',
    running_release_url: null,
    latest: 'v1.0.0',
    update_available: false,
    last_check_at: null,
    last_success_at: null,
    last_check_error: null,
    release_notes: null,
    release_url: null,
    release_published_at: null,
    latest_prerelease: false,
  },
};

vi.mock('@/api/admin', () => ({
  applyRollback: vi.fn(),
  applyUpdate: vi.fn(),
  cancelPendingUpdate: vi.fn(),
  checkUpdatesNow: vi.fn(),
  forcePendingUpdate: vi.fn(),
  getSystemStatus: vi.fn(() => Promise.resolve({ data: systemStatus })),
  getTransferActivity: vi.fn(() =>
    Promise.resolve({
      data: { active_uploads: 0, active_downloads: 0, maintenance_enabled: false, pending_update: null },
    }),
  ),
  getUpdaterJob: vi.fn(),
  getUpdaterStatus: api.getUpdaterStatus,
  runLiveChecks: vi.fn(),
  getUpdatesSettings: vi.fn(() => Promise.resolve({ data: { api_url: server.apiUrl } })),
  updateUpdatesSettings: api.updateUpdatesSettings,
  getAutoUpdateSettings: api.getAutoUpdateSettings,
  updateAutoUpdateSettings: vi.fn(),
}));
vi.mock('@/api/notifications', () => ({ getStreamToken: vi.fn() }));
vi.mock('@/composables/useSSE', () => ({
  useSSE: () => ({ start: vi.fn(), stop: vi.fn(), connected: ref(false), givenUp: ref(false) }),
}));
const ui = vi.hoisted(() => ({ pushToast: vi.fn(), confirm: vi.fn() }));
vi.mock('@/stores/ui', () => ({ useUiStore: () => ui }));

import { getSystemStatus } from '@/api/admin';
import AdminSystem from '@/views/AdminSystem.vue';

const AUTO = { scope: 'minor', channel: 'stable', min_age_hours: 24, skipped_tag: null };

beforeEach(() => {
  server.autoUpdates = true;
  server.apiUrl = 'https://api.github.com/repos/o/r/releases';
  ui.pushToast.mockReset();
  vi.mocked(getSystemStatus).mockClear();
  api.getAutoUpdateSettings
    .mockReset()
    .mockImplementation(() => Promise.resolve({ data: { ...AUTO, enabled: server.autoUpdates } }));
  api.getUpdaterStatus.mockReset().mockImplementation(() =>
    Promise.resolve({
      data: {
        current_tag: 'v1.0.0',
        rollback_target: null,
        rollback_alembic_head_known: true,
        job_in_progress: null,
        backup_default: true,
        backup_on_db_change: true,
        auto_update: {
          ...AUTO,
          enabled: server.autoUpdates,
          schedule_enabled: true,
          schedule_kind: 'daily',
          daily_time: '03:00',
          interval_minutes: 60,
        },
      },
    }),
  );
  // What the route does: another URL switches automatic updates off.
  api.updateUpdatesSettings.mockReset().mockImplementation((p: { api_url: string }) => {
    if (p.api_url !== server.apiUrl) server.autoUpdates = false;
    server.apiUrl = p.api_url;
    return Promise.resolve({ data: { api_url: server.apiUrl } });
  });
});

async function mountPage() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminSystem, {
    global: {
      plugins: [i18n],
      stubs: {
        AdminPageHeader: { template: '<header><slot /></header>' },
        TunableFields: true,
        RouterLink: { template: '<a><slot /></a>' },
      },
    },
  });
  await flushPromises();
  return w;
}

type Page = Awaited<ReturnType<typeof mountPage>>;

async function saveUrl(w: Page, url: string) {
  const form = w.findAll('#updates form').find((f) => f.find('input[type="url"]').exists());
  if (!form) throw new Error('no update URL form');
  await form.get('input[type="url"]').setValue(url);
  await form.trigger('submit');
  await flushPromises();
}

const scope = (w: Page) => w.get<HTMLSelectElement>('[data-testid="auto-update-scope"]');
const warned = () => ui.pushToast.mock.calls.some(([text]) => text === en.admin_updates.auto_off_after_url);

describe('AdminSystem - the update-check URL', () => {
  it('shows automatic updates off once another URL is saved, and says why', async () => {
    const w = await mountPage();
    const autoBox = () => w.get<HTMLInputElement>('[data-testid="auto-update-enabled"]').element;
    const autoLine = () => w.get('[data-testid="auto-update-line"]').text();
    expect(autoBox().checked).toBe(true);
    expect(autoLine()).not.toContain(en.admin_system.update.auto.off);

    await saveUrl(w, 'https://updates.example.test/releases');

    expect(api.updateUpdatesSettings).toHaveBeenCalledWith({ api_url: 'https://updates.example.test/releases' });
    expect(autoBox().checked).toBe(false);
    expect(autoLine()).toContain(en.admin_system.update.auto.off);
    // Quietly unticked, the box read as if nothing had happened: the admin is
    // told, and the note stays until they close it.
    expect(ui.pushToast).toHaveBeenCalledWith(en.admin_updates.auto_off_after_url, 'warn', 0);
    w.unmount();
  });

  // Nothing was switched off, so nothing is said and the section below is
  // not read again - which threw away an edit the admin had not saved yet.
  it.each([
    ['the same URL', true, 'https://api.github.com/repos/o/r/releases'],
    ['another URL while automatic updates are off', false, 'https://updates.example.test/releases'],
  ])('%s leaves the automatic updates section alone', async (_case, on, url) => {
    server.autoUpdates = on;
    const w = await mountPage();
    await scope(w).setValue('patch'); // not saved

    await saveUrl(w, url);

    expect(api.updateUpdatesSettings).toHaveBeenCalledWith({ api_url: url });
    expect(warned()).toBe(false);
    expect(scope(w).element.value).toBe('patch');
    expect(api.getAutoUpdateSettings).toHaveBeenCalledTimes(1);
    w.unmount();
  });

  // The server drops the cached release whenever the URL changes, so the version
  // card must be read again or it keeps offering the old source's release.
  it.each([
    ['another URL with automatic updates on', true, 'https://updates.example.test/releases', 2],
    ['another URL with automatic updates off', false, 'https://updates.example.test/releases', 2],
    ['the same URL', true, 'https://api.github.com/repos/o/r/releases', 1],
  ])('%s: the version card is read %i time(s)', async (_case, on, url, reads) => {
    server.autoUpdates = on;
    const w = await mountPage();
    expect(vi.mocked(getSystemStatus)).toHaveBeenCalledTimes(1);

    await saveUrl(w, url);

    expect(vi.mocked(getSystemStatus)).toHaveBeenCalledTimes(reads);
    w.unmount();
  });
});
