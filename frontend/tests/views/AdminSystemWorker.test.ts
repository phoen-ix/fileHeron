/* The System page says whether the background worker is alive. Nothing did: the
 * live checks were the database, Redis and the antivirus, while every alarm and
 * every mail is sent BY the worker - so a stopped one was silence (audit
 * 2026-12-13). The server now reports the worker's heartbeat as a fourth check.
 * Mounted with the real page over a stand-in server. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';

import en from '@/i18n/locales/en.json';

interface WorkerProbe {
  status: string;
  error_type: string | null;
  last_seen: string | null;
}

const server = vi.hoisted((): { worker: unknown } => ({ worker: null }));

function systemStatus() {
  return {
    live: {
      checked_at: null,
      db: { status: 'ok', error_type: null },
      redis: { status: 'ok', error_type: null },
      av: { status: 'ok', error_type: null },
      worker: server.worker as WorkerProbe,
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
}

vi.mock('@/api/admin', () => ({
  applyRollback: vi.fn(),
  applyUpdate: vi.fn(),
  cancelPendingUpdate: vi.fn(),
  checkUpdatesNow: vi.fn(),
  forcePendingUpdate: vi.fn(),
  getSystemStatus: vi.fn(() => Promise.resolve({ data: systemStatus() })),
  getTransferActivity: vi.fn(() =>
    Promise.resolve({
      data: { active_uploads: 0, active_downloads: 0, maintenance_enabled: false, pending_update: null },
    }),
  ),
  getUpdaterJob: vi.fn(),
  getUpdaterStatus: vi.fn(() => Promise.resolve({ data: { job_in_progress: null } })),
  runLiveChecks: vi.fn(),
}));
vi.mock('@/api/notifications', () => ({ getStreamToken: vi.fn() }));
vi.mock('@/composables/useSSE', () => ({
  useSSE: () => ({ start: vi.fn(), stop: vi.fn(), connected: ref(false), givenUp: ref(false) }),
}));
vi.mock('@/utils/staleBundle', () => ({ reloadAfterUpdate: vi.fn(), takeUpdateDoneNotice: () => null }));

import AdminSystem from '@/views/AdminSystem.vue';

async function page(worker: WorkerProbe) {
  server.worker = worker;
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminSystem, {
    global: {
      plugins: [i18n],
      stubs: {
        AdminPageHeader: { template: '<header><slot /></header>' },
        AutoUpdateSection: true,
        TunableFields: true,
        UpdatesSection: true,
        RouterLink: { template: '<a><slot /></a>' },
      },
    },
  });
  await flushPromises();
  return w;
}

beforeEach(() => {
  setActivePinia(createPinia());
});

describe('AdminSystem - the background worker', () => {
  it('shows a running worker like the other checks, with nothing to add', async () => {
    const w = await page({ status: 'ok', error_type: null, last_seen: '2026-12-13T07:41:00' });
    const pill = w.get('[data-testid="live-worker"]');
    expect(pill.text()).toBe('ok');
    expect(pill.classes()).toContain('ok');
    expect(w.text()).toContain(en.admin_system.live.worker);
    expect(w.find('[data-testid="live-worker-down"]').exists()).toBe(false);
  });

  it('says when a stopped worker was last seen and what that costs', async () => {
    const w = await page({ status: 'down', error_type: null, last_seen: '2026-12-12T21:04:00' });
    expect(w.get('[data-testid="live-worker"]').classes()).toContain('danger');
    const line = w.get('[data-testid="live-worker-down"]').text();
    expect(line).toContain('Last sign of life');
    expect(line).toContain('2026');
    expect(line).toContain('no mail is sent');
    expect(line).not.toContain('{when}');
  });

  it('says so when the worker has never been seen', async () => {
    const w = await page({ status: 'down', error_type: null, last_seen: null });
    expect(w.get('[data-testid="live-worker-down"]').text()).toBe(en.admin_system.live.worker_never);
  });

  it('names the failure, not a verdict, when the heartbeat could not be read', async () => {
    const w = await page({ status: 'unknown', error_type: 'ConnectionError', last_seen: null });
    expect(w.get('[data-testid="live-worker"]').classes()).toContain('danger');
    expect(w.text()).toContain('ConnectionError');
    expect(w.find('[data-testid="live-worker-down"]').exists()).toBe(false);
  });
});
