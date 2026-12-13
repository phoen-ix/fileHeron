/* The Update dialog's "Back up database first" box: it starts from the admin
 * setting (or the choice stored with a postponed update), its value reaches the
 * API on both update paths, rollback does not offer it, and the job banner shows
 * the executor's phase, backup directory and warnings. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';

import en from '@/i18n/locales/en.json';

const applyUpdate = vi.fn();
const forcePendingUpdate = vi.fn();
const applyRollback = vi.fn();
const getUpdaterStatus = vi.fn();
const getUpdaterJob = vi.fn();
const getTransferActivity = vi.fn();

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
    latest: 'v1.1.0',
    update_available: true,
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
  applyRollback: (...a: unknown[]) => applyRollback(...a),
  applyUpdate: (...a: unknown[]) => applyUpdate(...a),
  cancelPendingUpdate: vi.fn(),
  checkUpdatesNow: vi.fn(),
  forcePendingUpdate: (...a: unknown[]) => forcePendingUpdate(...a),
  getSystemStatus: vi.fn(async () => ({ data: systemStatus })),
  getTransferActivity: () => getTransferActivity(),
  getUpdaterJob: (id: string) => getUpdaterJob(id),
  getUpdaterStatus: () => getUpdaterStatus(),
  runLiveChecks: vi.fn(),
}));
vi.mock('@/api/notifications', () => ({ getStreamToken: vi.fn() }));
vi.mock('@/composables/useSSE', () => ({
  useSSE: () => ({ start: vi.fn(), stop: vi.fn(), connected: ref(false), givenUp: ref(false) }),
}));
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast: vi.fn(), confirm: vi.fn() }) }));

import AdminSystem from '@/views/AdminSystem.vue';

function updaterStatus(over: Record<string, unknown> = {}) {
  return {
    data: {
      current_tag: 'v1.0.0',
      rollback_target: 'v0.9.0',
      rollback_alembic_head_known: true,
      job_in_progress: null,
      backup_default: true,
      backup_on_db_change: true,
      ...over,
    },
  };
}

function activity(pending: Record<string, unknown> | null = null) {
  return {
    data: {
      active_uploads: 0,
      active_downloads: 0,
      maintenance_enabled: !!pending,
      pending_update: pending,
    },
  };
}

async function makeWrapper() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminSystem, {
    attachTo: document.body,
    global: {
      plugins: [i18n],
      stubs: {
        RouterLink: true,
        TunableFields: true,
        UpdatesSection: true,
        AutoUpdateSection: true,
        AdminPageHeader: {
          template: '<header><slot name="title" /><slot /><slot name="actions" /></header>',
        },
      },
    },
  });
  await flushPromises();
  return w;
}

async function openDialog(w: Awaited<ReturnType<typeof makeWrapper>>, label: string) {
  const btn = w.findAll('button').find((b) => b.text().includes(label));
  expect(btn, `no button labelled ${label}`).toBeTruthy();
  await btn!.trigger('click');
  await flushPromises();
}

async function submit(w: Awaited<ReturnType<typeof makeWrapper>>) {
  await w.find('.fh-modal input[type="password"]').setValue('pw');
  await w.find('.fh-modal form').trigger('submit');
  await flushPromises();
}

const backupBox = (w: Awaited<ReturnType<typeof makeWrapper>>) =>
  w.find<HTMLInputElement>('[data-testid="update-backup"]');

describe('AdminSystem update dialog - pre-update backup', () => {
  beforeEach(() => {
    for (const f of [
      applyUpdate,
      forcePendingUpdate,
      applyRollback,
      getUpdaterStatus,
      getUpdaterJob,
      getTransferActivity,
    ]) {
      f.mockReset();
    }
    getTransferActivity.mockResolvedValue(activity());
    applyUpdate.mockResolvedValue({
      data: { job_id: 'job-1', action: 'update', target_tag: 'v1.1.0' },
    });
    forcePendingUpdate.mockResolvedValue({
      data: { job_id: 'job-2', action: 'update', target_tag: 'v1.1.0' },
    });
    applyRollback.mockResolvedValue({
      data: { job_id: 'job-3', action: 'rollback', target_tag: 'v0.9.0' },
    });
    getUpdaterJob.mockReturnValue(new Promise(() => {}));
  });

  it('starts checked when the setting is on and sends backup=true', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    const w = await makeWrapper();
    await openDialog(w, 'Update to v1.1.0');
    expect(backupBox(w).element.checked).toBe(true);
    await submit(w);
    expect(applyUpdate).toHaveBeenCalledWith('pw', 'v1.1.0', false, true);
    w.unmount();
  });

  it('starts unchecked when the setting is off, notes the forced backup, and sends backup=false', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ backup_default: false }));
    const w = await makeWrapper();
    await openDialog(w, 'Update to v1.1.0');
    expect(backupBox(w).element.checked).toBe(false);
    expect(w.find('[data-testid="update-backup-forced"]').exists()).toBe(true);
    await submit(w);
    expect(applyUpdate).toHaveBeenCalledWith('pw', 'v1.1.0', false, false);
    w.unmount();
  });

  it('the admin can override the default', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    const w = await makeWrapper();
    await openDialog(w, 'Update to v1.1.0');
    await backupBox(w).setValue(false);
    await submit(w);
    expect(applyUpdate).toHaveBeenCalledWith('pw', 'v1.1.0', false, false);
    w.unmount();
  });

  it('"Update now" on a postponed update starts from the stored choice and sends it', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ backup_default: true }));
    getTransferActivity.mockResolvedValue(
      activity({
        target_tag: 'v1.1.0',
        deadline_iso: '2999-01-01T00:00:00',
        requested_by_id: 1,
        backup: false,
      }),
    );
    const w = await makeWrapper();
    await openDialog(w, 'Update now');
    expect(backupBox(w).element.checked).toBe(false);
    await submit(w);
    expect(forcePendingUpdate).toHaveBeenCalledWith('pw', false);
    w.unmount();
  });

  // The field carried the `autofocus` attribute. A browser honours that once
  // per page and not at all while something else has the focus - here the
  // button that opened the dialog - so the admin had to click into the field.
  it('puts the focus in the password field every time it opens', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    const w = await makeWrapper();
    const field = () => w.find('.fh-modal input[type="password"]').element;

    await openDialog(w, 'Update to v1.1.0');
    expect(document.activeElement).toBe(field());

    await w
      .findAll('.fh-modal button')
      .find((b) => b.text() === en.common.cancel)!
      .trigger('click');
    expect(w.find('.fh-modal').exists()).toBe(false);

    await openDialog(w, 'Update to v1.1.0');
    expect(document.activeElement).toBe(field());
    expect(field().hasAttribute('autofocus')).toBe(false);
    w.unmount();
  });

  it('marks a pre-release as a testing release on the card, the banner and the dialog', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    systemStatus.version.latest_prerelease = true;
    try {
      const w = await makeWrapper();
      expect(w.findAll('[data-testid="testing-badge"]')).toHaveLength(2);
      expect(w.text()).not.toContain(en.admin_system.version.never_checked);
      await openDialog(w, 'Update to v1.1.0');
      expect(w.find('.fh-modal [data-testid="testing-badge"]').text()).toBe(en.admin_system.version.testing_badge);
      w.unmount();
    } finally {
      systemStatus.version.latest_prerelease = false;
    }
  });

  it('a stable release carries no testing badge', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    const w = await makeWrapper();
    expect(w.text()).not.toContain(en.admin_system.version.never_checked);
    await openDialog(w, 'Update to v1.1.0');
    expect(w.find('[data-testid="testing-badge"]').exists()).toBe(false);
    w.unmount();
  });

  it('rollback offers no backup box', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    const w = await makeWrapper();
    await openDialog(w, 'Roll back');
    expect(backupBox(w).exists()).toBe(false);
    await submit(w);
    expect(applyRollback).toHaveBeenCalledWith('pw');
    w.unmount();
  });

  it('the job banner shows the phase, the backup directory and the warnings', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ job_in_progress: 'job-1' }));
    getUpdaterJob.mockResolvedValue({
      data: {
        id: 'job-1',
        action: 'update',
        target_tag: 'v1.1.0',
        state: 'restarting',
        started_at: '',
        finished_at: null,
        log_tail: [],
        error: null,
        previous_tag: 'v1.0.0',
        rollback_reason: null,
        phase: 'syncing_infra',
        backup_dir: 'backups/pre-update/2026-09-26_120000_v1.0.0-to-v1.1.0',
        warnings: ['clamav did not come up healthy'],
      },
    });
    const w = await makeWrapper();
    const banner = w.find('.job-banner');
    expect(banner.text()).toContain(en.admin_system.update.phase.syncing_infra);
    expect(banner.text()).toContain('backups/pre-update/2026-09-26_120000_v1.0.0-to-v1.1.0');
    expect(banner.text()).toContain('clamav did not come up healthy');
    w.unmount();
  });

  it('an unknown phase from a newer executor is not rendered as a raw key', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ job_in_progress: 'job-1' }));
    getUpdaterJob.mockResolvedValue({
      data: {
        id: 'job-1',
        action: 'update',
        target_tag: 'v1.1.0',
        state: 'pulling',
        started_at: '',
        finished_at: null,
        log_tail: [],
        error: null,
        previous_tag: 'v1.0.0',
        rollback_reason: null,
        phase: 'something_new',
      },
    });
    const w = await makeWrapper();
    expect(w.find('.job-banner').text()).not.toContain('admin_system.update.phase');
    expect(w.find('.job-phase').exists()).toBe(false);
    w.unmount();
  });
});

describe('AdminSystem - automatic updates on the update card', () => {
  const auto = (over: Record<string, unknown> = {}) => ({
    enabled: true,
    scope: 'patch',
    channel: 'stable',
    min_age_hours: 24,
    schedule_enabled: true,
    schedule_kind: 'daily',
    daily_time: '03:30',
    interval_minutes: 60,
    skipped_tag: null,
    ...over,
  });
  const line = (w: Awaited<ReturnType<typeof makeWrapper>>) => w.find('[data-testid="auto-update-line"]');

  beforeEach(() => {
    getUpdaterStatus.mockReset();
    getTransferActivity.mockReset();
    getTransferActivity.mockResolvedValue(activity());
  });

  it('says when it is off', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ auto_update: auto({ enabled: false }) }));
    const w = await makeWrapper();
    expect(line(w).text()).toContain('Automatic updates are off.');
    w.unmount();
  });

  it('says what it installs, after how long, and when', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ auto_update: auto() }));
    const w = await makeWrapper();
    expect(line(w).text()).toContain(
      'Automatic updates install patch releases 24 h after publication, daily at 03:30.',
    );
    w.unmount();
  });

  it('warns when the task is switched off on Scheduled tasks', async () => {
    getUpdaterStatus.mockResolvedValue(
      updaterStatus({ auto_update: auto({ schedule_enabled: false, scope: 'minor' }) }),
    );
    const w = await makeWrapper();
    expect(line(w).text()).toContain('patch and minor releases');
    expect(line(w).text()).toContain('nothing is installed');
    w.unmount();
  });

  it('names the Testing channel, and not the Stable one', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ auto_update: auto({ channel: 'testing' }) }));
    const w = await makeWrapper();
    expect(line(w).text()).toContain(en.admin_system.update.auto.channel_testing);
    w.unmount();
    getUpdaterStatus.mockResolvedValue(updaterStatus({ auto_update: auto() }));
    const s = await makeWrapper();
    expect(line(s).text()).not.toContain(en.admin_system.update.auto.channel_testing);
    s.unmount();
  });

  it('names a release it will not retry', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ auto_update: auto({ skipped_tag: 'v1.0.1' }) }));
    const w = await makeWrapper();
    expect(line(w).text()).toContain('v1.0.1 failed to install automatically');
    w.unmount();
  });

  it('an older backend without the block shows no line', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus());
    const w = await makeWrapper();
    expect(line(w).exists()).toBe(false);
    w.unmount();
  });

  it('the pending banner says the automatic updater scheduled it', async () => {
    getUpdaterStatus.mockResolvedValue(updaterStatus({ auto_update: auto() }));
    getTransferActivity.mockResolvedValue(
      activity({
        target_tag: 'v1.1.0',
        deadline_iso: '2026-09-27T04:00:00',
        requested_by_id: null,
        origin: 'auto',
      }),
    );
    const w = await makeWrapper();
    expect(w.find('.pending-banner').text()).toContain(en.admin_system.update.postpone.by_auto);
    w.unmount();
  });
});
