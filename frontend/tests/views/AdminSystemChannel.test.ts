/* The release channel and "Check now" against what the version card shows
 * (B7-08, F3-03). Saving the channel re-runs the release check on the server and
 * Stable drops a cached pre-release, yet the page reloaded only the updater
 * status: the card kept offering the pre-release the admin had just left, and
 * Update installed it. And "Check now" called any release that differed from the
 * running one "new", an older one included. Mounted with the real
 * AutoUpdateSection over a stand-in server. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';

import en from '@/i18n/locales/en.json';

const server = vi.hoisted(() => ({
  channel: 'testing',
  running: 'v2.36.0',
  latest: 'v2.37.0',
  prerelease: true,
}));
const api = vi.hoisted(() => ({ checkUpdatesNow: vi.fn() }));

function version() {
  return {
    running: server.running,
    sha: 'abc',
    running_release_url: null,
    latest: server.latest,
    // What the server decides with release_check.is_newer.
    update_available: server.latest > server.running,
    last_check_at: null,
    last_success_at: null,
    last_check_error: null,
    release_notes: null,
    release_url: null,
    release_published_at: null,
    latest_prerelease: server.prerelease,
  };
}

const AUTO = { enabled: false, scope: 'minor', min_age_hours: 24, skipped_tag: null };

vi.mock('@/api/admin', () => ({
  applyRollback: vi.fn(),
  applyUpdate: vi.fn(),
  cancelPendingUpdate: vi.fn(),
  checkUpdatesNow: api.checkUpdatesNow,
  forcePendingUpdate: vi.fn(),
  getSystemStatus: vi.fn(() =>
    Promise.resolve({
      data: {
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
        version: version(),
      },
    }),
  ),
  getTransferActivity: vi.fn(() =>
    Promise.resolve({
      data: { active_uploads: 0, active_downloads: 0, maintenance_enabled: false, pending_update: null },
    }),
  ),
  getUpdaterJob: vi.fn(),
  getUpdaterStatus: vi.fn(() =>
    Promise.resolve({
      data: {
        current_tag: server.running,
        rollback_target: null,
        rollback_alembic_head_known: true,
        job_in_progress: null,
        backup_default: true,
        backup_on_db_change: true,
        auto_update: {
          ...AUTO,
          channel: server.channel,
          schedule_enabled: true,
          schedule_kind: 'daily',
          daily_time: '03:30',
          interval_minutes: 60,
        },
      },
    }),
  ),
  runLiveChecks: vi.fn(),
  getUpdatesSettings: vi.fn(() => Promise.resolve({ data: { api_url: 'https://api.github.com/repos/o/r/releases' } })),
  updateUpdatesSettings: vi.fn(),
  getAutoUpdateSettings: vi.fn(() => Promise.resolve({ data: { ...AUTO, channel: server.channel } })),
  // What the route does: a channel change re-runs the check, and Stable drops
  // the cached pre-release.
  updateAutoUpdateSettings: vi.fn((p: { channel: string }) => {
    server.channel = p.channel;
    if (p.channel === 'stable' && server.prerelease) {
      server.latest = 'v2.36.0';
      server.prerelease = false;
    }
    return Promise.resolve({ data: { ...AUTO, channel: server.channel } });
  }),
}));
vi.mock('@/api/notifications', () => ({ getStreamToken: vi.fn() }));
vi.mock('@/composables/useSSE', () => ({
  useSSE: () => ({ start: vi.fn(), stop: vi.fn(), connected: ref(false), givenUp: ref(false) }),
}));
const ui = vi.hoisted(() => ({ pushToast: vi.fn(), confirm: vi.fn() }));
vi.mock('@/stores/ui', () => ({ useUiStore: () => ui }));

import AdminSystem from '@/views/AdminSystem.vue';

beforeEach(() => {
  Object.assign(server, { channel: 'testing', running: 'v2.36.0', latest: 'v2.37.0', prerelease: true });
  ui.pushToast.mockReset();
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

const offered = (w: Awaited<ReturnType<typeof mountPage>>) =>
  w.findAll('button').some((b) => b.text() === en.admin_system.update.btn_update.replace('{v}', 'v2.37.0'));

describe('AdminSystem - the release channel and the version card', () => {
  it('stops offering the pre-release as soon as Stable is saved', async () => {
    const w = await mountPage();
    expect(offered(w)).toBe(true);
    expect(w.find('[data-testid="testing-badge"]').exists()).toBe(true);

    await w.get('[data-testid="auto-update-channel"]').setValue('stable');
    await w.get('#auto-update form').trigger('submit');
    await flushPromises();

    expect(server.channel).toBe('stable');
    expect(offered(w)).toBe(false);
    expect(w.find('[data-testid="testing-badge"]').exists()).toBe(false);
    w.unmount();
  });

  it('does not call an older release found by "Check now" new', async () => {
    // A testing host on a pre-release that went back to Stable.
    Object.assign(server, { channel: 'stable', running: 'v2.37.0', latest: 'v2.36.0', prerelease: false });
    api.checkUpdatesNow.mockResolvedValue({ data: { ok: true, latest_version: 'v2.36.0' } });
    const w = await mountPage();

    const check = w.findAll('button').find((b) => b.text() === en.admin_system.update.check_now);
    if (!check) throw new Error('no Check now button');
    await check.trigger('click');
    await flushPromises();

    expect(ui.pushToast).toHaveBeenCalledWith(en.admin_system.update.check_now_toast.none, 'success');
    expect(ui.pushToast).not.toHaveBeenCalledWith(
      en.admin_system.update.check_now_toast.found.replace('{v}', 'v2.36.0'),
      'success',
    );
    w.unmount();
  });

  it('still says "found" for a real upgrade', async () => {
    Object.assign(server, { channel: 'stable', latest: 'v2.36.1', prerelease: false });
    api.checkUpdatesNow.mockResolvedValue({ data: { ok: true, latest_version: 'v2.36.1' } });
    const w = await mountPage();

    const check = w.findAll('button').find((b) => b.text() === en.admin_system.update.check_now);
    if (!check) throw new Error('no Check now button');
    await check.trigger('click');
    await flushPromises();

    expect(ui.pushToast).toHaveBeenCalledWith(
      en.admin_system.update.check_now_toast.found.replace('{v}', 'v2.36.1'),
      'success',
    );
    w.unmount();
  });
});
