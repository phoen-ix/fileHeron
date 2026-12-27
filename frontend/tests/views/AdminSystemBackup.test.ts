/* The System page says whether this server is backed up, and whether a copy of
 * the one file no backup holds (.env) is kept elsewhere. A fresh install had no
 * backup and nothing in the app said so (promotion analysis, F-033). The server
 * reads what scripts/backup.sh records on the host. Mounted with the real page
 * over a stand-in server; the tick is clicked the way an admin clicks it. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';

import en from '@/i18n/locales/en.json';

interface Backup {
  last: { finished_at: string; name: string; offsite: boolean | null } | null;
  stale: boolean;
  env_copy_confirmed_at: string | null;
}

const server = vi.hoisted((): { backup: unknown; confirmed: boolean[] } => ({ backup: undefined, confirmed: [] }));

function systemStatus() {
  const ok = { status: 'ok', error_type: null };
  return {
    live: { checked_at: null, db: ok, redis: ok, av: ok, worker: { ...ok, last_seen: null } },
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
    ...(server.backup === undefined ? {} : { backup: server.backup as Backup }),
  };
}

vi.mock('@/api/admin', () => ({
  applyRollback: vi.fn(),
  applyUpdate: vi.fn(),
  cancelPendingUpdate: vi.fn(),
  checkUpdatesNow: vi.fn(),
  confirmEnvCopy: vi.fn((confirmed: boolean) => {
    server.confirmed.push(confirmed);
    const before = server.backup as Backup;
    server.backup = { ...before, env_copy_confirmed_at: confirmed ? '2026-12-27T10:15:00' : null };
    return Promise.resolve({ data: server.backup });
  }),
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

async function page(backup: Backup | undefined) {
  server.backup = backup;
  server.confirmed = [];
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminSystem, {
    attachTo: document.body,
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

const texts = en.admin_system.backup;

beforeEach(() => {
  setActivePinia(createPinia());
  document.body.innerHTML = '';
});

describe('AdminSystem - backups', () => {
  it('says so when no backup has ever run, and how to switch one on', async () => {
    const w = await page({ last: null, stale: true, env_copy_confirmed_at: null });
    const last = w.get('[data-testid="backup-last"]');
    expect(last.text()).toContain(texts.never);
    expect(last.text()).toContain('install-units.sh');
    expect(last.get('.pill').classes()).toContain('danger');
    expect(w.find('[data-testid="backup-offsite"]').exists()).toBe(false);
  });

  it('shows a recent backup as fine and names a missing offsite copy without alarm', async () => {
    const w = await page({
      last: { finished_at: '2026-12-27T03:04:12', name: '2026-12-27_030412', offsite: null },
      stale: false,
      env_copy_confirmed_at: null,
    });
    const last = w.get('[data-testid="backup-last"]');
    expect(last.get('.pill').classes()).toContain('ok');
    expect(last.text()).toContain('2026');
    expect(last.text()).not.toContain(texts.stale);
    const offsite = w.get('[data-testid="backup-offsite"]');
    expect(offsite.text()).toBe(texts.offsite_none);
    expect(offsite.find('.pill').exists()).toBe(false);
  });

  it('warns about a backup older than two days and about a failed offsite copy', async () => {
    const w = await page({
      last: { finished_at: '2026-12-20T03:04:12', name: '2026-12-20_030412', offsite: false },
      stale: true,
      env_copy_confirmed_at: null,
    });
    const last = w.get('[data-testid="backup-last"]');
    expect(last.get('.pill').classes()).toContain('warn');
    expect(last.text()).toContain(texts.stale);
    const offsite = w.get('[data-testid="backup-offsite"]');
    expect(offsite.text()).toBe(texts.offsite_failed);
    expect(offsite.get('.pill').classes()).toContain('danger');
  });

  it('keeps reminding about the copy of .env until the admin ticks the box, and lets them take it back', async () => {
    const w = await page({
      last: { finished_at: '2026-12-27T03:04:12', name: 'n', offsite: true },
      stale: false,
      env_copy_confirmed_at: null,
    });
    const state = () => w.get('[data-testid="backup-env-copy"]');
    const box = w.get<HTMLInputElement>('[data-testid="backup-env-confirm"]');
    expect(state().text()).toBe(texts.env_open);
    expect(box.element.checked).toBe(false);
    expect(w.text()).toContain(texts.env_help);

    await box.setValue(true);
    await flushPromises();
    expect(server.confirmed).toEqual([true]);
    expect(state().get('.pill').classes()).toContain('ok');
    expect(state().text()).toContain('2026');
    expect(box.element.checked).toBe(true);

    await box.setValue(false);
    await flushPromises();
    expect(server.confirmed).toEqual([true, false]);
    expect(state().text()).toBe(texts.env_open);
  });

  it('shows no card for a server that does not report backups yet', async () => {
    // A tab that is newer than the backend it talks to, mid-update.
    const w = await page(undefined);
    expect(w.find('[data-testid="backup-card"]').exists()).toBe(false);
    expect(w.text()).toContain(en.admin_system.live.heading);
  });
});
