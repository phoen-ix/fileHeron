<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';

import {
  applyRollback,
  applyUpdate,
  cancelPendingUpdate,
  checkUpdatesNow,
  confirmEnvCopy,
  forcePendingUpdate,
  getSystemStatus,
  getTransferActivity,
  getUpdaterJob,
  getUpdaterStatus,
  runLiveChecks,
  type SystemStatusResponse,
  type TransferActivity,
  type UpdaterJob,
  type UpdaterStatus,
} from '@/api/admin';
import { getStreamToken } from '@/api/notifications';
import AdminPageHeader from '@/components/admin/AdminPageHeader.vue';
import AutoUpdateSection from '@/components/admin/AutoUpdateSection.vue';
import TunableFields from '@/components/admin/TunableFields.vue';
import UpdatesSection from '@/components/admin/UpdatesSection.vue';
import ModalShell from '@/components/ModalShell.vue';
import { useApiError } from '@/composables/useApiError';
import { useSSE } from '@/composables/useSSE';
import { useUiStore } from '@/stores/ui';
import { formatInSiteTime } from '@/utils/datetime';
import { reloadAfterUpdate, takeUpdateDoneNotice } from '@/utils/staleBundle';

const { t, te, locale } = useI18n();
const { describe } = useApiError();
const ui = useUiStore();

const status = ref<SystemStatusResponse | null>(null);
const loading = ref(true);
const errorMsg = ref<string | null>(null);
const refreshedAt = ref<Date | null>(null);

// --- Self-update state ---
const updaterStatus = ref<UpdaterStatus | null>(null);
const updaterUnreachable = ref(false);
const activeJob = ref<UpdaterJob | null>(null);
const logPre = ref<HTMLElement | null>(null);

// Follow the newest log line as it streams in (sticky-bottom: don't yank the
// view if the operator has scrolled up to read earlier output).
watch(
  () => activeJob.value?.log_tail?.length ?? 0,
  async () => {
    const el = logPre.value;
    const stick = !el || el.scrollHeight - el.scrollTop - el.clientHeight < 48;
    await nextTick();
    if (stick && logPre.value) logPre.value.scrollTop = logPre.value.scrollHeight;
  },
);
const confirming = ref<null | 'update' | 'rollback' | 'force'>(null);
const passwordInput = ref('');
// "Back up database first" - starts from the admin setting (or the choice
// stored when the update was postponed); rollback does not offer it.
const backupBeforeUpdate = ref(true);
const confirmError = ref<string | null>(null);
const submitting = ref(false);
const checking = ref(false);
let jobPollHandle: ReturnType<typeof setInterval> | null = null;
let unmounted = false;

// --- Maintenance / drain-before-update ---
const transferActivity = ref<TransferActivity | null>(null);
const pendingUpdate = computed(() => transferActivity.value?.pending_update ?? null);
const activeTransfers = computed(
  () => (transferActivity.value?.active_uploads ?? 0) + (transferActivity.value?.active_downloads ?? 0),
);
let activityPollHandle: ReturnType<typeof setInterval> | null = null;

async function loadTransferActivity() {
  try {
    const { data } = await getTransferActivity();
    transferActivity.value = data;
    // Poll while an update is postponed so the banner counts down + clears when
    // the drain worker fires the update.
    if (data.pending_update) startActivityPoll();
    else stopActivityPoll();
  } catch {
    // updater/admin endpoint unreachable - leave the existing state.
  }
}

function startActivityPoll() {
  if (activityPollHandle) return;
  activityPollHandle = setInterval(() => void loadTransferActivity(), 5000);
}

function stopActivityPoll() {
  if (activityPollHandle) clearInterval(activityPollHandle);
  activityPollHandle = null;
}

async function onCancelPending() {
  try {
    await cancelPendingUpdate();
    ui.pushToast(t('admin_system.update.postpone.cancelled'), 'success');
    await loadTransferActivity();
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  }
}

async function onCheckNow() {
  checking.value = true;
  try {
    const { data } = await checkUpdatesNow();
    // Refresh status so the version card picks up the new cache - after a
    // failed check too: its "checked" time and error are the card's to show.
    await load();
    if (!data.ok) {
      ui.pushToast(
        t('admin_system.update.check_now_toast.error', {
          err: data.error ?? 'unknown',
        }),
        'error',
      );
      return;
    }
    // The card's own upgrade test, not "differs from running": a testing host
    // that went back to Stable caches an OLDER release and was told "found".
    if (data.latest_version && status.value?.version.update_available) {
      ui.pushToast(t('admin_system.update.check_now_toast.found', { v: data.latest_version }), 'success');
    } else {
      ui.pushToast(t('admin_system.update.check_now_toast.none'), 'success');
    }
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    checking.value = false;
  }
}

async function load() {
  loading.value = true;
  errorMsg.value = null;
  try {
    const { data } = await getSystemStatus();
    status.value = data;
    refreshedAt.value = new Date();
  } catch (err) {
    errorMsg.value = describe(err);
  } finally {
    loading.value = false;
  }
}

// --- Live-check trigger ---
const liveRunning = ref(false);

async function onRunLiveChecks() {
  liveRunning.value = true;
  try {
    const { data } = await runLiveChecks();
    if (status.value) status.value.live = data.live;
    ui.pushToast(t('admin_system.live.rerun_done'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    liveRunning.value = false;
  }
}

// "I have stored a copy of .env": the statement is the admin's; the server keeps
// when it was made and ends the reminder here and on the Overview.
const envCopySaving = ref(false);
async function onEnvCopy(confirmed: boolean) {
  envCopySaving.value = true;
  try {
    const { data } = await confirmEnvCopy(confirmed);
    if (status.value) status.value.backup = data;
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    envCopySaving.value = false;
  }
}

// Debounce so a burst of cron events doesn't fire N reloads in a
// single tick (the next cron run-finished event arrives before this
// reload's response lands).
let reloadTimer: ReturnType<typeof setTimeout> | null = null;
function scheduleReload() {
  if (reloadTimer) clearTimeout(reloadTimer);
  reloadTimer = setTimeout(() => {
    reloadTimer = null;
    void load();
  }, 500);
}

const sse = useSSE({
  async url() {
    const { data } = await getStreamToken();
    return `/api/admin/system/stream?token=${encodeURIComponent(data.token)}`;
  },
  events: ['cron_run'],
  onMessage() {
    // We don't try to reconstruct the table from the event payload -
    // simpler to re-fetch the whole status and let the existing
    // render path do its thing.
    scheduleReload();
  },
});

async function loadUpdaterStatus() {
  try {
    const { data } = await getUpdaterStatus();
    updaterStatus.value = data;
    updaterUnreachable.value = false;
    if (data.job_in_progress && activeJob.value?.id !== data.job_in_progress) {
      void pollJob(data.job_in_progress);
    }
  } catch {
    // 503 here = updater container not deployed yet. Hide the buttons
    // gracefully rather than spamming errors.
    updaterUnreachable.value = true;
  }
}

// Saving another update-check URL switches automatic updates off on the server
// (B7-03): say so - the box was unticked without a word - remount their section
// so it reads them again, and refresh the line on the update card. Any other
// save changed nothing there, and a remount would drop an unsaved edit.
const autoUpdateKey = ref(0);
function onUpdatesSaved(urlChanged: boolean) {
  if (!urlChanged) return;
  // The server drops the cached release with the old source, so the version
  // card and the Update banner must not keep offering it.
  void load();
  if (!updaterStatus.value?.auto_update?.enabled) return;
  autoUpdateKey.value += 1;
  void loadUpdaterStatus();
  ui.pushToast(t('admin_updates.auto_off_after_url'), 'warn', 0);
}

// A channel change re-ran the release check on the server (stable drops a
// cached pre-release), so the version card and its Update offer reload too:
// left stale, Update installed the pre-release the admin had just left.
function onAutoUpdateSaved() {
  void loadUpdaterStatus();
  void load();
}

async function pollJob(jobId: string) {
  if (jobPollHandle) clearInterval(jobPollHandle);
  jobPollHandle = null;
  // Terminal once, toast once. The first tick is awaited and the interval was
  // armed AFTER it unconditionally - so a job already finished on the first
  // look re-armed the poll and toasted again, and an unmount landing during
  // that first request left a 2 s poll running with nothing to show it.
  let finished = false;
  const tick = async () => {
    if (finished) return;
    try {
      const { data } = await getUpdaterJob(jobId);
      if (finished) return;
      activeJob.value = data;
      if (data.state === 'healthy' || data.state === 'failed' || data.state === 'rolled_back') {
        finished = true;
        if (jobPollHandle) clearInterval(jobPollHandle);
        jobPollHandle = null;
        // Backend reports the new running_version after restart - refresh.
        void load();
        void loadUpdaterStatus();
        if (data.state === 'healthy') {
          ui.pushToast(t('admin_system.update.toast.done', { tag: data.target_tag }), 'success');
          // This tab still runs the bundle from before the update, and its
          // next lazy page would 404 on a chunk the update replaced.
          void reloadAfterUpdate(data.id, data.target_tag);
        } else if (data.state === 'rolled_back') {
          // Self-heal: the update failed but the updater restored the previous
          // version automatically. Prod is up - warn, don't alarm.
          ui.pushToast(
            t('admin_system.update.toast.rolled_back', {
              tag: data.target_tag,
              prev: data.previous_tag ?? '-',
            }),
            'warn',
          );
        } else {
          ui.pushToast(
            t('admin_system.update.toast.failed', {
              err: data.error ?? 'unknown',
            }),
            'error',
          );
        }
      }
    } catch {
      // Network blip - try again on next tick.
    }
  };
  await tick();
  if (finished || unmounted) return;
  jobPollHandle = setInterval(tick, 2000);
}

// Focused by hand on every opening, the way StepUpDialog does. The field
// carried `autofocus`, which a browser honours once per page and not at all
// while something else has the focus - here the button that opened this.
const passwordField = ref<HTMLInputElement | null>(null);

async function openConfirm(kind: 'update' | 'rollback' | 'force') {
  confirming.value = kind;
  passwordInput.value = '';
  confirmError.value = null;
  void nextTick(() => passwordField.value?.focus());
  const settingDefault = updaterStatus.value?.backup_default ?? true;
  backupBeforeUpdate.value = kind === 'force' ? (pendingUpdate.value?.backup ?? settingDefault) : settingDefault;
  if (kind === 'update') {
    // Refresh the in-flight transfer counts so the dialog can offer "postpone".
    await loadTransferActivity();
  }
}

function closeConfirm() {
  if (submitting.value) return;
  confirming.value = null;
  passwordInput.value = '';
  confirmError.value = null;
}

async function submitConfirm(postpone = false) {
  if (!confirming.value || !passwordInput.value) return;
  submitting.value = true;
  confirmError.value = null;
  try {
    if (confirming.value === 'update') {
      const tag = status.value?.version.latest;
      if (!tag) {
        ui.pushToast(t('admin_system.update.toast.no_target'), 'error');
        return;
      }
      const { data } = await applyUpdate(passwordInput.value, tag, postpone, backupBeforeUpdate.value);
      if (data.postponed) {
        ui.pushToast(t('admin_system.update.postpone.enabled_toast'), 'success');
        await loadTransferActivity();
      } else if (data.job_id) {
        void pollJob(data.job_id);
      }
    } else if (confirming.value === 'force') {
      const { data } = await forcePendingUpdate(passwordInput.value, backupBeforeUpdate.value);
      await loadTransferActivity();
      if (data.job_id) void pollJob(data.job_id);
    } else {
      const { data } = await applyRollback(passwordInput.value);
      void pollJob(data.job_id);
    }
    confirming.value = null;
    passwordInput.value = '';
  } catch (err) {
    // Inline error in the modal (the toast alone was easy to miss, and a
    // wrong password left the modal looking like nothing happened).
    confirmError.value = describe(err);
    ui.pushToast(describe(err), 'error');
  } finally {
    submitting.value = false;
  }
}

const jobInFlight = computed(
  () => activeJob.value !== null && ['queued', 'pulling', 'restarting', 'rolling_back'].includes(activeJob.value.state),
);

// Executors that back up and sync infra report a finer-grained phase; an
// unknown one (a newer executor than this SPA) is simply not shown.
// One sentence on the update card: whether releases install themselves, and when.
const autoUpdateLine = computed(() => {
  const a = updaterStatus.value?.auto_update;
  if (!a) return null;
  if (!a.enabled) return t('admin_system.update.auto.off');
  const scope = t(`admin_system.update.auto.scope.${a.scope}`);
  let line: string;
  if (!a.schedule_enabled) line = t('admin_system.update.auto.on_paused', { scope });
  else if (a.schedule_kind === 'daily')
    line = t('admin_system.update.auto.on_daily', {
      scope,
      hours: a.min_age_hours,
      time: a.daily_time,
    });
  else
    line = t('admin_system.update.auto.on_interval', {
      scope,
      hours: a.min_age_hours,
      minutes: a.interval_minutes,
    });
  if (a.channel === 'testing') line = `${line} ${t('admin_system.update.auto.channel_testing')}`;
  return a.skipped_tag ? `${line} ${t('admin_system.update.auto.skipped', { tag: a.skipped_tag })}` : line;
});

const phaseLabel = computed(() => {
  const phase = activeJob.value?.phase;
  const key = `admin_system.update.phase.${phase}`;
  return phase && te(key) ? t(key) : null;
});

onMounted(() => {
  const reloadedFor = takeUpdateDoneNotice();
  if (reloadedFor) {
    ui.pushToast(t('admin_system.update.toast.reloaded', { tag: reloadedFor }), 'success');
  }
  void load();
  void loadUpdaterStatus();
  void loadTransferActivity();
  sse.start();
});

onBeforeUnmount(() => {
  unmounted = true;
  if (jobPollHandle) clearInterval(jobPollHandle);
  if (reloadTimer) clearTimeout(reloadTimer);
  stopActivityPoll();
});

function fmtTime(iso: string | null): string {
  return formatInSiteTime(iso, locale.value, { second: '2-digit' });
}

// What a worker that is not `ok` costs, with its last tick when there is one.
// Only the worker gets a sentence: it is the one check whose failure nothing
// else announces - every alarm and every mail is sent by the worker itself.
const workerDownLine = computed(() => {
  const w = status.value?.live.worker;
  if (!w || w.status === 'ok' || w.error_type) return null;
  return w.last_seen
    ? t('admin_system.live.worker_stale', { when: fmtTime(w.last_seen) })
    : t('admin_system.live.worker_never');
});

// The word for a check's result; a value this page does not know stays as sent.
function liveStatus(s: string): string {
  const key = `admin_system.live.status.${s}`;
  return te(key) ? t(key) : s;
}

function statusClass(s: string): string {
  if (s === 'ok') return 'pill ok';
  if (s === 'skipped') return 'pill warn';
  return 'pill danger';
}

// `last_24h.failure` only, the same sum the Overview shows. A cron that
// swallows its own error reports it through `cron_tracker.mark_failed`, which
// records a FAILED run (so it is in this count) and stores no
// result_summary; the old extra "result_summary.ok === false" term could
// therefore never see a real failure any more, and what it did count was
// imap_poll's tolerated transient blip - a success - so this headline
// disagreed with the Scheduled-tasks table underneath it.
const headlineFailures = computed(() => {
  if (!status.value) return 0;
  return status.value.crons.reduce((acc, c) => acc + c.last_24h.failure, 0);
});
</script>

<template>
  <section class="system-page">
    <AdminPageHeader>
      <p class="page-sub">{{ t('admin_system.sub') }}</p>
      <template #actions>
        <div class="actions">
          <button class="btn-secondary" :disabled="loading" @click="load">
            {{ loading ? t('common.loading') : t('admin_system.refresh') }}
          </button>
          <span v-if="refreshedAt" class="refreshed">
            {{ t('admin_system.refreshed_at', { when: fmtTime(refreshedAt.toISOString()) }) }}
          </span>
        </div>
      </template>
    </AdminPageHeader>

    <p v-if="errorMsg" class="error">{{ errorMsg }}</p>

    <template v-if="status">
      <!-- version + update banner -->
      <section v-if="status.version" class="card">
        <div class="card-header">
          <h2>{{ t('admin_system.version.heading') }}</h2>
          <button type="button" class="btn-secondary" :disabled="checking" @click="onCheckNow">
            {{ checking ? t('common.loading') : t('admin_system.update.check_now') }}
          </button>
        </div>
        <dl class="kv-grid">
          <dt>{{ t('admin_system.version.running') }}</dt>
          <dd>
            <span class="fh-mono">{{ status.version.running }}</span>
            <span v-if="status.version.sha && status.version.sha !== 'unknown'" class="sha">
              ({{ status.version.sha.slice(0, 12) }})
            </span>
            <a
              v-if="status.version.running_release_url"
              :href="status.version.running_release_url"
              target="_blank"
              rel="noopener noreferrer"
              class="changelog-link"
            >
              {{ t('admin_system.version.changelog') }} ↗
            </a>
          </dd>
          <dt>{{ t('admin_system.version.latest') }}</dt>
          <dd>
            <span v-if="status.version.latest" class="fh-mono">{{ status.version.latest }}</span>
            <span v-else class="muted">{{ t('admin_system.version.never_checked') }}</span>
            <span v-if="status.version.latest_prerelease" class="fh-pill" data-state="warn" data-testid="testing-badge">
              {{ t('admin_system.version.testing_badge') }}
            </span>
            <span v-if="status.version.last_check_at" class="sha">
              ·
              {{ t('admin_system.version.checked', { when: fmtTime(status.version.last_check_at) }) }}
            </span>
            <span
              v-if="status.version.last_success_at && status.version.last_success_at !== status.version.last_check_at"
              class="sha"
            >
              ·
              {{
                t('admin_system.version.last_success', {
                  when: fmtTime(status.version.last_success_at),
                })
              }}
            </span>
            <a
              v-if="status.version.release_url"
              :href="status.version.release_url"
              target="_blank"
              rel="noopener noreferrer"
              class="changelog-link"
            >
              {{ t('admin_system.version.changelog') }} ↗
            </a>
          </dd>
          <template v-if="status.version.last_check_error">
            <dt>{{ t('admin_system.version.error') }}</dt>
            <dd>
              <span class="error-line">{{ status.version.last_check_error }}</span>
            </dd>
          </template>
        </dl>

        <p v-if="autoUpdateLine" class="auto-line" data-testid="auto-update-line">
          {{ autoUpdateLine }}
          <RouterLink :to="{ name: 'admin-system', hash: '#auto-update' }">{{
            t('admin_system.update.auto.settings_link')
          }}</RouterLink>
        </p>

        <div v-if="status.version.update_available" class="update-banner">
          <div class="banner-text">
            <strong>
              {{ t('admin_system.version.update_available_title', { v: status.version.latest }) }}
              <span
                v-if="status.version.latest_prerelease"
                class="fh-pill"
                data-state="warn"
                data-testid="testing-badge"
              >
                {{ t('admin_system.version.testing_badge') }}
              </span>
            </strong>
            <p v-if="status.version.release_published_at" class="banner-sub">
              {{
                t('admin_system.version.published', {
                  when: fmtTime(status.version.release_published_at),
                })
              }}
            </p>
          </div>
          <div class="banner-actions">
            <button
              v-if="!updaterUnreachable && !jobInFlight && !pendingUpdate"
              type="button"
              class="btn-primary"
              @click="openConfirm('update')"
            >
              {{ t('admin_system.update.btn_update', { v: status.version.latest }) }}
            </button>
            <a
              v-if="status.version.release_url"
              :href="status.version.release_url"
              target="_blank"
              rel="noopener noreferrer"
              class="btn-secondary"
            >
              {{ t('admin_system.version.view_release') }} ↗
            </a>
          </div>
        </div>

        <div v-if="pendingUpdate && !jobInFlight" class="pending-banner">
          <div class="banner-text">
            <strong>{{ t('admin_system.update.postpone.pending_title', { v: pendingUpdate.target_tag }) }}</strong>
            <p v-if="pendingUpdate.origin === 'auto'" class="banner-sub">
              {{ t('admin_system.update.postpone.by_auto') }}
            </p>
            <p class="banner-sub">
              {{
                t('admin_system.update.postpone.waiting', {
                  up: transferActivity?.active_uploads ?? 0,
                  down: transferActivity?.active_downloads ?? 0,
                })
              }}
            </p>
            <p class="banner-sub">
              {{
                t('admin_system.update.postpone.deadline', {
                  when: fmtTime(pendingUpdate.deadline_iso),
                })
              }}
            </p>
          </div>
          <div class="banner-actions">
            <button type="button" class="btn-primary" @click="openConfirm('force')">
              {{ t('admin_system.update.postpone.force_now') }}
            </button>
            <button type="button" class="btn-secondary" @click="onCancelPending">
              {{ t('admin_system.update.postpone.cancel') }}
            </button>
          </div>
        </div>

        <div v-if="updaterStatus?.rollback_target && !jobInFlight" class="rollback-row">
          <span class="rollback-text">
            {{ t('admin_system.update.rollback_available', { v: updaterStatus.rollback_target }) }}
            <span v-if="updaterStatus.rollback_alembic_head_known === false" class="rollback-warning">
              {{ t('admin_system.update.rollback_head_unknown') }}
            </span>
          </span>
          <button type="button" class="btn-secondary" @click="openConfirm('rollback')">
            {{ t('admin_system.update.btn_rollback') }}
          </button>
        </div>

        <div v-if="activeJob" class="job-banner" :data-state="activeJob.state">
          <div class="job-header">
            <strong>
              {{
                activeJob.state === 'healthy'
                  ? t('admin_system.update.job.done', { tag: activeJob.target_tag })
                  : activeJob.state === 'failed'
                    ? t('admin_system.update.job.failed', { tag: activeJob.target_tag })
                    : t(`admin_system.update.job.${activeJob.state}`, { tag: activeJob.target_tag })
              }}
            </strong>
            <span v-if="jobInFlight && phaseLabel" class="job-phase">{{ phaseLabel }}</span>
            <span v-if="activeJob.error" class="error-line">{{ activeJob.error }}</span>
            <span v-if="activeJob.backup_dir" class="job-backup">
              {{ t('admin_system.update.job.backup_dir', { dir: activeJob.backup_dir }) }}
            </span>
          </div>
          <div v-if="activeJob.warnings?.length" class="fh-notice job-warnings" data-tone="warn">
            <strong>{{ t('admin_system.update.job.warnings') }}</strong>
            <ul>
              <li v-for="(w, i) in activeJob.warnings" :key="i">{{ w }}</li>
            </ul>
          </div>
          <details v-if="activeJob.log_tail.length > 0" class="job-log" open>
            <summary>{{ t('admin_system.update.job.log') }}</summary>
            <pre ref="logPre">{{ activeJob.log_tail.join('\n') }}</pre>
          </details>
        </div>

        <details v-if="status.version.update_available && status.version.release_notes" class="release-notes">
          <summary>{{ t('admin_system.version.release_notes') }}</summary>
          <pre>{{ status.version.release_notes }}</pre>
        </details>
      </section>

      <!-- live -->
      <section class="card">
        <div class="card-header">
          <h2>{{ t('admin_system.live.heading') }}</h2>
          <button type="button" class="btn-secondary" :disabled="liveRunning" @click="onRunLiveChecks">
            {{ liveRunning ? t('common.loading') : t('admin_system.live.rerun') }}
          </button>
        </div>
        <p v-if="status.live.checked_at" class="fh-field-help live-checked">
          {{ t('admin_system.live.checked', { when: fmtTime(status.live.checked_at) }) }}
        </p>
        <dl class="kv-grid">
          <dt>{{ t('admin_system.live.db') }}</dt>
          <dd>
            <span :class="statusClass(status.live.db.status)">{{ liveStatus(status.live.db.status) }}</span>
            <span v-if="status.live.db.error_type" class="error-line">{{ status.live.db.error_type }}</span>
          </dd>
          <dt>{{ t('admin_system.live.redis') }}</dt>
          <dd>
            <span :class="statusClass(status.live.redis.status)">{{ liveStatus(status.live.redis.status) }}</span>
            <span v-if="status.live.redis.error_type" class="error-line">{{ status.live.redis.error_type }}</span>
          </dd>
          <dt>{{ t('admin_system.live.av') }}</dt>
          <dd>
            <span :class="statusClass(status.live.av.status)">{{ liveStatus(status.live.av.status) }}</span>
            <span v-if="status.live.av.error_type" class="error-line">{{ status.live.av.error_type }}</span>
          </dd>
          <dt>{{ t('admin_system.live.worker') }}</dt>
          <dd>
            <span :class="statusClass(status.live.worker.status)" data-testid="live-worker">
              {{ liveStatus(status.live.worker.status) }}
            </span>
            <span v-if="status.live.worker.error_type" class="error-line">{{ status.live.worker.error_type }}</span>
            <span v-else-if="workerDownLine" class="error-line" data-testid="live-worker-down">
              {{ workerDownLine }}
            </span>
          </dd>
        </dl>
      </section>

      <!-- backups: what scripts/backup.sh recorded on the host, and the one
           file no backup holds -->
      <section v-if="status.backup" id="backups" class="card" data-testid="backup-card">
        <div class="card-header">
          <h2>{{ t('admin_system.backup.heading') }}</h2>
        </div>
        <dl class="kv-grid">
          <dt>{{ t('admin_system.backup.last') }}</dt>
          <dd data-testid="backup-last">
            <template v-if="status.backup.last">
              <span :class="status.backup.stale ? 'pill warn' : 'pill ok'">
                {{ fmtTime(status.backup.last.finished_at) }}
              </span>
              <span v-if="status.backup.stale" class="error-line">{{ t('admin_system.backup.stale') }}</span>
            </template>
            <template v-else>
              <span class="pill danger">{{ t('admin_system.backup.never') }}</span>
              <span class="error-line">{{ t('admin_system.backup.never_help') }}</span>
            </template>
          </dd>
          <template v-if="status.backup.last">
            <dt>{{ t('admin_system.backup.offsite') }}</dt>
            <dd data-testid="backup-offsite">
              <span v-if="status.backup.last.offsite === true" class="pill ok">
                {{ t('admin_system.backup.offsite_ok') }}
              </span>
              <span v-else-if="status.backup.last.offsite === false" class="pill danger">
                {{ t('admin_system.backup.offsite_failed') }}
              </span>
              <span v-else>{{ t('admin_system.backup.offsite_none') }}</span>
            </dd>
          </template>
          <dt>{{ t('admin_system.backup.env_copy') }}</dt>
          <dd data-testid="backup-env-copy">
            <span v-if="status.backup.env_copy_confirmed_at" class="pill ok">
              {{ t('admin_system.backup.env_confirmed', { when: fmtTime(status.backup.env_copy_confirmed_at) }) }}
            </span>
            <span v-else class="pill warn">{{ t('admin_system.backup.env_open') }}</span>
          </dd>
        </dl>
        <label class="checkbox backup-check">
          <input
            type="checkbox"
            data-testid="backup-env-confirm"
            :checked="!!status.backup.env_copy_confirmed_at"
            :disabled="envCopySaving"
            @change="onEnvCopy(($event.target as HTMLInputElement).checked)"
          />
          <span>
            <span class="cb-label">{{ t('admin_system.backup.env_confirm') }}</span>
            <span class="cb-help">{{ t('admin_system.backup.env_help') }}</span>
          </span>
        </label>
      </section>

      <!-- headline counters -->
      <section class="counters">
        <div class="counter">
          <span class="counter-num">{{ headlineFailures }}</span>
          <span class="counter-label">{{ t('admin_system.counters.cron_failures_24h') }}</span>
        </div>
        <div class="counter">
          <span class="counter-num">{{ status.email_undeliverable_24h }}</span>
          <span class="counter-label">{{ t('admin_system.counters.email_undeliverable_24h') }}</span>
        </div>
      </section>

      <!-- update / rollback confirm modal -->
      <ModalShell v-if="confirming" :open="true" @close="closeConfirm">
        <h2 class="modal-h2">
          {{
            confirming === 'update'
              ? t('admin_system.update.confirm.title_update', { v: status.version.latest })
              : confirming === 'force'
                ? t('admin_system.update.postpone.force_title', { v: pendingUpdate?.target_tag })
                : t('admin_system.update.confirm.title_rollback', {
                    v: updaterStatus?.rollback_target,
                  })
          }}
          <span
            v-if="confirming === 'update' && status.version.latest_prerelease"
            class="fh-pill"
            data-state="warn"
            data-testid="testing-badge"
          >
            {{ t('admin_system.version.testing_badge') }}
          </span>
        </h2>
        <p class="modal-body">
          {{
            confirming === 'rollback'
              ? t('admin_system.update.confirm.body_rollback')
              : t('admin_system.update.confirm.body')
          }}
        </p>
        <div
          v-if="confirming === 'rollback' && updaterStatus?.rollback_alembic_head_known === false"
          class="fh-notice"
          data-tone="warn"
        >
          {{ t('admin_system.update.rollback_head_unknown_confirm') }}
        </div>
        <div v-if="confirming === 'update' && activeTransfers > 0" class="fh-notice" data-tone="warn">
          {{
            t('admin_system.update.postpone.active_notice', {
              up: transferActivity?.active_uploads ?? 0,
              down: transferActivity?.active_downloads ?? 0,
            })
          }}
        </div>
        <form @submit.prevent="submitConfirm(false)">
          <label v-if="confirming !== 'rollback'" class="checkbox backup-check">
            <input v-model="backupBeforeUpdate" type="checkbox" data-testid="update-backup" />
            <span>
              <span class="cb-label">{{ t('admin_system.update.backup.label') }}</span>
              <span class="cb-help">{{ t('admin_system.update.backup.help') }}</span>
              <span
                v-if="!backupBeforeUpdate && updaterStatus?.backup_on_db_change !== false"
                class="cb-help"
                data-testid="update-backup-forced"
              >
                {{ t('admin_system.update.backup.forced_note') }}
              </span>
            </span>
          </label>
          <label class="fh-field">
            <span class="fh-field-label">{{ t('common.current_password') }}</span>
            <input
              ref="passwordField"
              v-model="passwordInput"
              type="password"
              class="fh-field-input"
              autocomplete="current-password"
              required
            />
          </label>
          <div v-if="confirmError" class="fh-notice" data-tone="error" role="alert">
            {{ confirmError }}
          </div>
          <div class="form-actions">
            <button type="submit" class="btn-primary" :disabled="submitting || !passwordInput">
              {{
                submitting
                  ? t('common.loading')
                  : confirming === 'update' && activeTransfers > 0
                    ? t('admin_system.update.postpone.update_now_anyway')
                    : t('admin_system.update.confirm.action')
              }}
            </button>
            <button
              v-if="confirming === 'update' && activeTransfers > 0"
              type="button"
              class="btn-secondary"
              :disabled="submitting || !passwordInput"
              @click="submitConfirm(true)"
            >
              {{ t('admin_system.update.postpone.postpone_btn') }}
            </button>
            <button type="button" class="btn-secondary" :disabled="submitting" @click="closeConfirm">
              {{ t('common.cancel') }}
            </button>
          </div>
        </form>
      </ModalShell>

      <!-- recent failures -->
      <section v-if="status.recent_failures.length > 0" class="card">
        <h2>{{ t('admin_system.failures.heading') }}</h2>
        <div class="fh-table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>{{ t('admin_system.failures.job') }}</th>
                <th>{{ t('admin_system.failures.at') }}</th>
                <th>{{ t('admin_system.failures.error') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in status.recent_failures" :key="r.id">
                <td>
                  <code>{{ r.job_name }}</code>
                </td>
                <td>{{ fmtTime(r.started_at) }}</td>
                <td class="error-cell">
                  <pre>{{ r.error_msg }}</pre>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </section>
    </template>

    <!-- Where updates come from + how long a postponed one waits for transfers
         to drain. Moved here from General (the release URL) and the old
         Advanced page (the drain wait) so the whole update story is one page. -->
    <section id="updates" class="card">
      <h2>{{ t('admin_updates.title') }}</h2>
      <UpdatesSection @saved="onUpdatesSaved" />
      <TunableFields route="admin-system" :headings="false" />
      <AutoUpdateSection :key="autoUpdateKey" @saved="onAutoUpdateSaved" />
    </section>
  </section>
</template>

<style scoped>
.auto-line {
  margin: var(--fh-space-2) 0 0;
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.system-page {
  padding: var(--fh-space-4) 0;
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-5);
}
.page-sub {
  color: var(--fh-subtle);
  margin: 0 0 var(--fh-space-3);
}
.actions {
  display: flex;
  align-items: center;
  gap: var(--fh-space-3);
}
.refreshed {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.card {
  background: var(--fh-paper-raised);
  padding: var(--fh-space-4);
  border: 1px solid var(--fh-hairline);
}
.card h2 {
  margin: 0 0 var(--fh-space-3);
  font-size: var(--fh-text-body-lg);
}
.kv-grid {
  display: grid;
  grid-template-columns: 100px 1fr;
  gap: var(--fh-space-2) var(--fh-space-3);
  margin: 0;
}
.kv-grid dt {
  color: var(--fh-subtle);
}
.kv-grid dd {
  margin: 0;
}
.error-line {
  color: var(--fh-danger);
  margin-left: var(--fh-space-2);
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
}
.sha {
  color: var(--fh-subtle);
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  margin-left: var(--fh-space-2);
}
.changelog-link {
  color: var(--fh-accent);
  font-size: var(--fh-text-body-sm);
  margin-left: var(--fh-space-2);
  text-decoration: none;
  white-space: nowrap;
}
.changelog-link:hover {
  text-decoration: underline;
}
.live-checked {
  margin: 0 0 var(--fh-space-2);
}
.card-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--fh-space-3);
  margin-bottom: var(--fh-space-3);
}
.card-header h2 {
  margin: 0;
}
.update-banner {
  margin-top: var(--fh-space-3);
  padding: var(--fh-space-3) var(--fh-space-4);
  background: #fff8e1;
  border: 1px solid #f1c40f;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--fh-space-3);
}
.pending-banner {
  margin-top: var(--fh-space-3);
  padding: var(--fh-space-3) var(--fh-space-4);
  background: #fff3cd;
  border: 1px solid #ffeeba;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--fh-space-3);
}
.banner-text strong {
  display: block;
}
.banner-sub {
  margin: var(--fh-space-1) 0 0;
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.release-notes {
  margin-top: var(--fh-space-3);
  font-size: var(--fh-text-body-sm);
}
.release-notes summary {
  cursor: pointer;
  color: var(--fh-subtle);
}
.release-notes pre {
  margin: var(--fh-space-2) 0 0;
  white-space: pre-wrap;
  max-height: 300px;
  overflow: auto;
  background: var(--fh-paper);
  padding: var(--fh-space-2);
  border: 1px solid var(--fh-hairline);
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
}
.banner-actions {
  display: flex;
  gap: var(--fh-space-2);
  align-items: center;
}
.rollback-row {
  margin-top: var(--fh-space-3);
  padding: var(--fh-space-2) var(--fh-space-3);
  background: var(--fh-paper-raised);
  border: 1px solid var(--fh-hairline);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: var(--fh-space-3);
}
.rollback-warning {
  display: block;
  color: var(--fh-warning);
}
.rollback-text {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.job-banner {
  margin-top: var(--fh-space-3);
  padding: var(--fh-space-3) var(--fh-space-4);
  border: 1px solid var(--fh-hairline);
  background: var(--fh-paper-raised);
}
.job-banner[data-state='failed'] {
  background: #f8d7da;
  border-color: #f5c6cb;
}
.job-banner[data-state='healthy'] {
  background: #d4edda;
  border-color: #c3e6cb;
}
/* Self-heal: update failed but the previous version was restored - amber, not red. */
.job-banner[data-state='rolling_back'],
.job-banner[data-state='rolled_back'] {
  background: #fff3cd;
  border-color: #ffeeba;
}
.job-header {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-1);
}
.job-phase,
.job-backup {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.job-backup {
  font-family: var(--fh-font-mono);
  word-break: break-all;
}
.job-warnings {
  margin-top: var(--fh-space-2);
}
.job-warnings ul {
  margin: var(--fh-space-1) 0 0;
  padding-left: var(--fh-space-4);
}
.checkbox {
  display: flex;
  gap: var(--fh-space-2);
  align-items: flex-start;
  padding: var(--fh-space-2) 0;
}
.cb-label {
  display: block;
}
.cb-help {
  display: block;
  font-size: var(--fh-text-body-sm);
  color: var(--fh-subtle);
}
.job-log {
  margin-top: var(--fh-space-2);
}
.job-log summary {
  cursor: pointer;
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.job-log pre {
  margin: var(--fh-space-2) 0 0;
  white-space: pre-wrap;
  max-height: 240px;
  overflow: auto;
  background: var(--fh-paper);
  padding: var(--fh-space-2);
  border: 1px solid var(--fh-hairline);
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
}
.btn-primary {
  padding: var(--fh-space-2) var(--fh-space-3);
  background: var(--fh-accent);
  color: var(--fh-paper);
  border: 1px solid var(--fh-accent);
  cursor: pointer;
  font: inherit;
}
.btn-primary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
.modal-h2 {
  font-family: var(--fh-font-display);
  font-size: 1.25rem;
  margin: 0 0 var(--fh-space-3);
}
.modal-body {
  margin: 0 0 var(--fh-space-3);
  color: var(--fh-ink);
  font-size: var(--fh-text-body-sm);
}
.form-actions {
  display: flex;
  gap: var(--fh-space-3);
  align-items: baseline;
  margin-top: var(--fh-space-3);
}
.counters {
  display: flex;
  gap: var(--fh-space-4);
}
.counter {
  background: var(--fh-paper-raised);
  padding: var(--fh-space-4);
  border: 1px solid var(--fh-hairline);
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-1);
}
.counter-num {
  font-family: var(--fh-font-display);
  font-size: 2.5rem;
  line-height: 1;
}
.counter-label {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
.data-table {
  width: 100%;
  border-collapse: collapse;
}
.data-table th,
.data-table td {
  text-align: left;
  padding: var(--fh-space-2) var(--fh-space-3);
  border-bottom: 1px solid var(--fh-hairline);
  font-size: var(--fh-text-body-sm);
  vertical-align: top;
}
.data-table th {
  color: var(--fh-subtle);
  font-weight: normal;
}
td code {
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  word-break: break-all;
}
.pill {
  display: inline-block;
  padding: 1px 8px;
  border-radius: 3px;
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  margin-right: 4px;
}
.pill.ok {
  background: #d4edda;
  color: #155724;
}
.pill.warn {
  background: #fff3cd;
  color: #856404;
}
.pill.danger {
  background: #f8d7da;
  color: #721c24;
}
.muted {
  color: var(--fh-subtle);
}
.error {
  color: var(--fh-danger);
}
.error-cell pre {
  margin: 0;
  white-space: pre-wrap;
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  max-height: 200px;
  overflow: auto;
}
.btn-secondary {
  padding: var(--fh-space-2) var(--fh-space-3);
  background: var(--fh-paper);
  border: 1px solid var(--fh-hairline);
  cursor: pointer;
}
.btn-secondary:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
