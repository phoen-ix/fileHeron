<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';

import { asEnvelope } from '@/api/client';
import { deleteFile, getDownloadUrl, getPreviewUrl, getShareZipUrl } from '@/api/files';
import {
  approveShare,
  decideAddedFiles,
  deleteShare,
  expireShareNow,
  getShare,
  registerFilesAdded,
  rejectShare,
  resubmitShare,
  updateShareDownloadLimit,
  updateShareExpiry,
} from '@/api/shares';
import ExpiryPicker from '@/components/ExpiryPicker.vue';
import FilePreviewModal from '@/components/FilePreviewModal.vue';
import FileRow from '@/components/FileRow.vue';
import FileUploadArea from '@/components/FileUploadArea.vue';
import PublicLinkPanel from '@/components/PublicLinkPanel.vue';
import { useApiError } from '@/composables/useApiError';
import { useSiteDateFormat } from '@/composables/useSiteDateFormat';
import { useUpload } from '@/composables/useUpload';
import { useUploadLeaveGuard } from '@/composables/useUploadLeaveGuard';
import { createSettledRegistrar } from '@/composables/settledRegistrar';
import { useAuthStore } from '@/stores/auth';
import { useSiteStore } from '@/stores/site';
import { useUiStore } from '@/stores/ui';
import type { ExternalRecipientStatus, FileInShareResponse, ShareResponse } from '@/types/api';
import { formatBytes } from '@/utils/bytes';
import { afterReadyLabel } from '@/utils/duration';
import { siteLocalIsoToUtcIso } from '@/utils/datetime';
import { groupByFolder } from '@/utils/folders';
import { shareStatePill } from '@/utils/statePill';

const route = useRoute();
const auth = useAuthStore();
const ui = useUiStore();
const { t } = useI18n();
const { formatDate, formatExpiry } = useSiteDateFormat();
const { describe } = useApiError();

const share = ref<ShareResponse | null>(null);

// Per outside address, whether its link mail went out. One "link emailed"
// for the whole block said so for a share still held, scanning or rejected,
// or whose link was revoked - nothing had been sent.
const LINK_STATUS_KEY: Record<ExternalRecipientStatus['link_status'], string> = {
  emailed: 'share_detail.external_link_emailed',
  pending: 'share_detail.external_link_pending',
  not_sent: 'share_detail.external_link_not_sent',
  not_requested: 'share_detail.external_link_not_requested',
};
const fileGroups = computed(() => groupByFolder(share.value?.files ?? []));
const loading = ref(true);
const errorMsg = ref<string | null>(null);
const expiringNow = ref(false);
const editingExpiry = ref(false);
// Picker emits string (local ISO), null (= "Never" preset), or
// undefined (mount-before-emit). saveExpiry maps these to the API:
// string → set; null → clear; undefined → no-op.
const newExpiryLocal = ref<string | null | undefined>(undefined);
const savingExpiry = ref(false);

// v1.1.0 download-limit edit modal state.
const editingLimit = ref(false);
const newLimitValue = ref<number | null>(null);
const newLimitClear = ref(false);
const savingLimit = ref(false);

const isOwner = computed(() => share.value?.created_by_id === auth.user?.id);
const isClient = computed(() => auth.user?.role === 'client');
const clientEyebrow = computed(() => {
  if (isOwner.value) return t('share_detail.client_eyebrow.mine');
  return share.value?.kind === 'inbound'
    ? t('share_detail.client_eyebrow.other_client')
    : t('share_detail.client_eyebrow.company');
});
// The one file left: deleting it ends the share, and its public link with it.
const isLastFile = computed(() => (share.value?.files ?? []).filter((f) => f.state !== 'deleted').length === 1);
const canManage = computed(() => isOwner.value || auth.user?.role === 'admin');
// Who may move the expiry or the download limit, and who may end the share,
// is the server's rule and it says so on the share (`share.may_change_lifetime`
// / `may_end`): for a client's upload every employee may, and the client who
// sent it may only end it. A server before v2.41.0 sends neither flag and
// knows only "the owner or an admin".
const canChangeLifetime = computed(() => share.value?.viewer_can_change_lifetime ?? canManage.value);
const canEnd = computed(() => share.value?.viewer_can_end ?? canManage.value);
// A held share too: approval refuses one whose expiry has passed until its
// sender extends it. Not a preset ("7 days after it is ready"): that cannot
// pass before the share is ready, and a date picked here, counted from now,
// would replace it - a slow approval then ran it out.
const canEditExpiry = computed(
  () =>
    canChangeLifetime.value &&
    (share.value?.state === 'active' || (share.value?.state === 'pending_approval' && !share.value.expires_in_sec)),
);

// Share-approval workflow (v1.24.0).
const approving = ref(false);
const rejecting = ref(false);
const resubmitting = ref(false);
const showRejectForm = ref(false);
const rejectReason = ref('');

// Files appended to an already-approved share carry their own decision. The
// share stays `active` throughout, so this is separate from approve/reject.
// Discarding deletes them for good, so it asks for a reason and a second click.
const decidingAdded = ref(false);
const showDiscardAddedForm = ref(false);
const addedAwaitingReview = computed(() => (share.value?.files_awaiting_review ?? []).length);
const canDecideAdded = computed(
  () =>
    addedAwaitingReview.value > 0 &&
    share.value?.state === 'active' &&
    // Same rule as the share-level decision: never your own content.
    share.value?.created_by_id !== auth.user?.id &&
    (auth.user?.role === 'admin' || auth.user?.role === 'employee'),
);

async function onDecideAdded(approve: boolean) {
  if (!share.value?.content_fingerprint) return;
  decidingAdded.value = true;
  try {
    const { data } = await decideAddedFiles(
      share.value.id,
      approve,
      share.value.content_fingerprint,
      approve ? null : rejectReason.value.trim() || null,
    );
    share.value = data;
    rejectReason.value = '';
    showDiscardAddedForm.value = false;
    ui.pushToast(
      approve ? t('approvals.added_files_approved_toast') : t('approvals.added_files_rejected_toast'),
      'success',
    );
  } catch (err) {
    if (asEnvelope(err)?.code === 'CONTENT_CHANGED') {
      // The set now holds files nobody reviewed: disarm the discard (its
      // reason is kept for the next attempt).
      showDiscardAddedForm.value = false;
      await load();
      ui.pushToast(t('approvals.content_changed'), 'warn');
      return;
    }
    ui.pushToast(describe(err), 'error');
  } finally {
    decidingAdded.value = false;
  }
}

async function onApprove() {
  if (!share.value) return;
  // The digest is mandatory server-side; without one the request would 422, so
  // reload rather than fire a request that cannot succeed.
  if (!share.value.content_fingerprint) {
    await load();
    ui.pushToast(t('approvals.content_changed'), 'warn');
    return;
  }
  approving.value = true;
  try {
    const { data } = await approveShare(share.value.id, share.value.content_fingerprint);
    share.value = data;
    ui.pushToast(t('approvals.approved_toast'), 'success');
  } catch (err) {
    // The owner added or removed something while this page was open. Reload so
    // the approver decides on what is actually there now.
    if (asEnvelope(err)?.code === 'CONTENT_CHANGED') {
      await load();
      ui.pushToast(t('approvals.content_changed'), 'warn');
      return;
    }
    ui.pushToast(describe(err), 'error');
  } finally {
    approving.value = false;
  }
}

async function onReject() {
  if (!share.value) return;
  rejecting.value = true;
  try {
    const { data } = await rejectShare(share.value.id, rejectReason.value.trim() || null);
    share.value = data;
    showRejectForm.value = false;
    rejectReason.value = '';
    ui.pushToast(t('approvals.rejected_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    rejecting.value = false;
  }
}

async function onResubmit() {
  if (!share.value) return;
  resubmitting.value = true;
  try {
    const { data } = await resubmitShare(share.value.id);
    share.value = data;
    ui.pushToast(t('approvals.resubmitted_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    resubmitting.value = false;
  }
}

async function onDiscard() {
  if (!share.value) return;
  if (!(await ui.confirm({ message: t('approvals.discard_confirm'), danger: true }))) return;
  try {
    await deleteShare(share.value.id);
    const { data } = await getShare(share.value.id);
    share.value = data;
    ui.pushToast(t('approvals.discarded_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  }
}

// Whether the byte routes will serve this viewer: the server says (an
// approver while "approvers may open files" is off is refused), and a spent
// download budget refuses every mint - the per-file Download and Preview too,
// which stayed offered after the ZIP button had gone.
const canFetchFiles = computed(
  () =>
    !!share.value &&
    share.value.viewer_can_fetch_files !== false &&
    (share.value.download_limit === null || (share.value.downloads_remaining ?? 0) > 0),
);

// Bulk-ZIP download of every clean file. Hidden when nothing is downloadable
// or the bytes are not this viewer's to fetch.
const downloadingZip = ref(false);
const canDownloadZip = computed(
  () => canFetchFiles.value && !!share.value && share.value.files.some((f) => f.state === 'clean'),
);
async function onDownloadZip() {
  if (!share.value) return;
  downloadingZip.value = true;
  try {
    const { data } = await getShareZipUrl(share.value.id);
    window.location.href = data.url;
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    downloadingZip.value = false;
  }
}

// Add-files panel (owner + active only; uploads are owner-only server-side).
const addUpload = useUpload(computed(() => share.value?.id ?? null));
useUploadLeaveGuard(addUpload.isActive);
const showAddFiles = ref(false);
const addingBusy = ref(false);
const notifyOnAdd = ref(auth.user?.share_notify_recipients_default ?? true);

// 'finalizing' counts as done (tusd post-finish races client-side; the
// register response re-reads authoritative file state). Mirrors ShareCreate.
const addAllDone = computed(
  () =>
    addUpload.items.value.length > 0 &&
    addUpload.items.value.every((i) => i.state === 'done' || i.state === 'finalizing'),
);

// Files already registered with the server in this add-files round. A partial
// failure used to return BEFORE registering anything, although the files that
// did finish were already attached to the share: they stayed unannounced and
// missing from the list until a reload, and "Cancel" looked like it undid them.
// The finished ones are registered (and shown) now; the rest after a retry.
const addRegistrar = createSettledRegistrar({
  shareId: () => share.value?.id ?? null,
  items: () => addUpload.items.value,
  register: async (id, fileIds, last) => {
    const { data } = await registerFilesAdded(id, {
      notify: last && notifyOnAdd.value,
      file_ids: fileIds,
    });
    share.value = data;
  },
});

// The server refuses every upload in maintenance mode. Said here, before the
// file is sent, the way the new-share form says it: this panel uploaded, was
// refused, and only then gave the reason. Same flag as the banner; the
// server's refusal still covers a panel that was open when it was set.
const site = useSiteStore();
const addBlockedByMaintenance = computed(() => site.maintenance?.enabled === true);

function startAddFiles() {
  addRegistrar.clear();
  addUpload.reset();
  replacing.value = null;
  notifyOnAdd.value = auth.user?.share_notify_recipients_default ?? true;
  showAddFiles.value = true;
}

// "Replace" on a file: the same upload as Add files, and once the new file
// is in, the old one is taken away. In that order, so the share - and a
// public link on it - never stands without a file: deleting first ended a
// one-file share and its link for good (promotion analysis F-016).
const replacing = ref<FileInShareResponse | null>(null);
let filesBeforeReplace = new Set<string>();

function startReplace(f: FileInShareResponse) {
  startAddFiles();
  replacing.value = f;
  filesBeforeReplace = new Set((share.value?.files ?? []).map((x) => x.id));
  // The recipients already have this file; its replacement is not news.
  notifyOnAdd.value = false;
}

/** Take the replaced file away - unless what came in still waits for its own
 *  approval, in which case the old one must stay until that is decided. */
async function finishReplace(old: FileInShareResponse): Promise<void> {
  const added = (share.value?.files ?? []).filter((x) => !filesBeforeReplace.has(x.id));
  if (added.length === 0) return;
  if (added.some((x) => x.approval_state === 'pending_review')) {
    ui.pushToast(t('share_detail.replace_waits', { name: old.original_filename }), 'info');
    return;
  }
  await deleteFile(old.id);
  await load();
  ui.pushToast(t('share_detail.replaced_toast', { name: old.original_filename }), 'success');
}

function cancelAddFiles() {
  addRegistrar.clear();
  addUpload.reset();
  replacing.value = null;
  showAddFiles.value = false;
}

async function onUploadAdded() {
  if (!share.value || addUpload.isActive.value) return;
  addingBusy.value = true;
  try {
    if (addUpload.items.value.some((i) => i.state === 'queued')) {
      await addUpload.start();
    }
    await addRegistrar.flush();
    if (!addAllDone.value) {
      ui.pushToast(t('share_detail.add_files_has_errors'), 'error');
      return;
    }
    const added = addRegistrar.count;
    const replaced = replacing.value;
    addRegistrar.clear();
    addUpload.reset();
    replacing.value = null;
    showAddFiles.value = false;
    if (replaced) await finishReplace(replaced);
    else ui.pushToast(t('share_detail.files_added_toast', { n: added }, added), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    addingBusy.value = false;
  }
}

const totalSize = computed(() => (share.value ? share.value.files.reduce((acc, f) => acc + f.size_bytes, 0) : 0));

async function load() {
  loading.value = true;
  errorMsg.value = null;
  try {
    const { data } = await getShare(route.params.id as string);
    share.value = data;
  } catch (err) {
    errorMsg.value = describe(err);
  } finally {
    loading.value = false;
  }
}

async function onEndShare() {
  if (!share.value) return;
  if (!(await ui.confirm({ message: t('share_detail.end_share_confirm'), danger: true }))) return;
  expiringNow.value = true;
  try {
    const { data } = await expireShareNow(share.value.id);
    share.value = data;
    ui.pushToast(t('share_detail.end_share_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    expiringNow.value = false;
  }
}

function startEditExpiry() {
  if (!share.value) return;
  newExpiryLocal.value = undefined;
  editingExpiry.value = true;
}

function cancelEditExpiry() {
  editingExpiry.value = false;
  newExpiryLocal.value = undefined;
}

async function saveExpiry() {
  if (!share.value || newExpiryLocal.value === undefined) return;
  savingExpiry.value = true;
  try {
    const { data } =
      newExpiryLocal.value === null
        ? await updateShareExpiry(share.value.id, { clear: true })
        : await updateShareExpiry(share.value.id, {
            // newExpiryLocal is a site-tz wall-clock string from ExpiryPicker;
            // convert via the site tz, not the browser's (matches ShareCreate).
            expires_at: siteLocalIsoToUtcIso(newExpiryLocal.value),
          });
    share.value = data;
    editingExpiry.value = false;
    newExpiryLocal.value = undefined;
    ui.pushToast(t('share_detail.expiry_saved_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    savingExpiry.value = false;
  }
}

function startEditLimit() {
  if (!share.value) return;
  newLimitValue.value = share.value.download_limit;
  newLimitClear.value = false;
  editingLimit.value = true;
}

function cancelEditLimit() {
  editingLimit.value = false;
  newLimitValue.value = null;
  newLimitClear.value = false;
}

async function saveLimit() {
  if (!share.value) return;
  if (!newLimitClear.value && (!newLimitValue.value || newLimitValue.value <= 0)) {
    return;
  }
  savingLimit.value = true;
  try {
    const { data } = await updateShareDownloadLimit(share.value.id, {
      limit: newLimitClear.value ? null : newLimitValue.value,
      clear: newLimitClear.value,
    });
    share.value = data;
    editingLimit.value = false;
    newLimitValue.value = null;
    newLimitClear.value = false;
    ui.pushToast(t('share_detail.limit_saved_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    savingLimit.value = false;
  }
}

async function onFileDeleted(_fileId: string) {
  if (!share.value) return;
  ui.pushToast(t('share_detail.file_deleted_toast'), 'success');
  // Re-fetch the share so the state pill picks up an auto-revoke when
  // the last file is removed (backend transitions active → revoked
  // with audit reason `last_file_deleted`). A naive local filter would
  // hide the file row but leave the stale "active" badge.
  await load();
}

// In-browser preview. Mint an inline `?dt=` URL on open; preview never
// consumes the share's download budget (separate endpoint).
const previewOpen = ref(false);
const previewFile = ref<FileInShareResponse | null>(null);
const previewUrl = ref<string | null>(null);

async function openPreview(file: FileInShareResponse) {
  previewFile.value = file;
  previewUrl.value = null;
  previewOpen.value = true;
  try {
    const { data } = await getPreviewUrl(file.id);
    previewUrl.value = data.url;
  } catch (err) {
    previewOpen.value = false;
    ui.pushToast(describe(err), 'error');
  }
}

function closePreview() {
  previewOpen.value = false;
  previewFile.value = null;
  previewUrl.value = null;
}

async function onPreviewDownload() {
  if (!previewFile.value) return;
  try {
    const { data } = await getDownloadUrl(previewFile.value.id);
    window.location.href = data.url;
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  }
}

onMounted(load);

// A link mail waits for the files (scan, approval): while one is pending the
// share is fetched again every PENDING_POLL_MS, so "link will be emailed"
// turns into "link emailed" without a reload. The page loaded it once before,
// and kept saying "will be emailed" after the mail had gone out (an e2e run of
// 2026-12-12 opened the share 3 s before the scan finished).
const PENDING_POLL_MS = 5000;
let pendingPoll: ReturnType<typeof setTimeout> | null = null;
let unmounted = false;
watch(share, (current) => {
  if (pendingPoll) clearTimeout(pendingPoll);
  pendingPoll = null;
  if (unmounted || !current?.external_recipient_status?.some((r) => r.link_status === 'pending')) return;
  pendingPoll = setTimeout(async () => {
    pendingPoll = null;
    try {
      const { data } = await getShare(current.id);
      if (!unmounted) share.value = data;
    } catch {
      // A failed refresh leaves the page as it was; a reload shows the error.
    }
  }, PENDING_POLL_MS);
});
onBeforeUnmount(() => {
  unmounted = true;
  if (pendingPoll) clearTimeout(pendingPoll);
});
</script>

<template>
  <div class="fh-page" data-density="operator">
    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>

    <div v-else-if="errorMsg" class="fh-notice" role="alert" data-tone="error">{{ errorMsg }}</div>

    <template v-else-if="share">
      <!-- A client reads whose it is, from their side: "outgoing · ID 582763C7"
           is the company's point of view and an internal number. -->
      <span v-if="isClient" class="fh-eyebrow" data-testid="share-eyebrow-client">{{ clientEyebrow }}</span>
      <span v-else class="fh-eyebrow">
        {{ t(`share_detail.eyebrow.${share.kind}`) }} · {{ t('share_detail.id') }}
        <span class="fh-mono id-token">{{ share.id.slice(0, 8) }}</span>
      </span>
      <h1 class="fh-display-md subject">
        {{ share.effective_subject || t('share_detail.no_subject') }}
      </h1>

      <div class="meta-row">
        <span class="fh-pill" :data-state="shareStatePill(share.state)">
          {{ t(`share_state.${share.state}`) }}
        </span>
        <span class="fh-kv">
          <span class="fh-kv-label">{{ t('share_detail.expires') }}</span>
          <span class="fh-kv-value">{{
            share.expires_in_sec ? afterReadyLabel(share.expires_in_sec, t) : formatExpiry(share.expires_at)
          }}</span>
          <button
            v-if="canEditExpiry && !editingExpiry"
            type="button"
            class="fh-btn-text edit-link"
            data-testid="edit-expiry"
            @click="startEditExpiry"
          >
            {{ t('share_detail.edit_expiry') }}
          </button>
        </span>
        <span class="fh-kv">
          <span class="fh-kv-label">{{ t('share_detail.created') }}</span>
          <span class="fh-kv-value">{{ formatDate(share.created_at) }}</span>
        </span>
        <span class="fh-kv">
          <span class="fh-kv-label">{{ t('share_detail.total') }}</span>
          <span class="fh-kv-value">{{ formatBytes(totalSize) }}</span>
        </span>
        <span v-if="!(isClient && share.download_limit === null)" class="fh-kv">
          <span class="fh-kv-label">{{ t('share_detail.download_limit') }}</span>
          <span class="fh-kv-value">
            <template v-if="share.download_limit !== null">
              {{
                t('share_detail.download_limit_value', {
                  used: share.download_limit - (share.downloads_remaining ?? 0),
                  total: share.download_limit,
                })
              }}
            </template>
            <template v-else>{{ t('share_detail.download_limit_none') }}</template>
          </span>
          <button
            v-if="canChangeLifetime && share.state === 'active' && !editingLimit"
            type="button"
            class="fh-btn-text edit-link"
            data-testid="edit-limit"
            @click="startEditLimit"
          >
            {{ t('share_detail.edit_limit') }}
          </button>
        </span>
      </div>

      <div v-if="editingLimit" class="edit-expiry-panel">
        <label class="fh-field">
          <input v-model="newLimitClear" type="checkbox" />
          <span class="toggle-name" style="margin-left: 8px">{{ t('share_detail.download_limit_clear') }}</span>
        </label>
        <label v-if="!newLimitClear" class="fh-field">
          <span class="fh-field-label">{{ t('share_detail.download_limit_new_label') }}</span>
          <input
            v-model.number="newLimitValue"
            class="fh-field-input fh-field-mono"
            type="number"
            min="1"
            max="100000"
            :placeholder="t('share_detail.download_limit_placeholder')"
          />
        </label>
        <div class="edit-expiry-actions">
          <button
            type="button"
            class="fh-btn"
            :disabled="savingLimit || (!newLimitClear && (!newLimitValue || newLimitValue <= 0))"
            @click="saveLimit"
          >
            {{ savingLimit ? t('common.loading') : t('common.save') }}
          </button>
          <button type="button" class="fh-btn-text" :disabled="savingLimit" @click="cancelEditLimit">
            {{ t('common.cancel') }}
          </button>
        </div>
      </div>

      <div v-if="editingExpiry" class="edit-expiry-panel">
        <ExpiryPicker v-model="newExpiryLocal" />
        <div class="edit-expiry-actions">
          <button
            type="button"
            class="fh-btn"
            :disabled="newExpiryLocal === undefined || savingExpiry"
            @click="saveExpiry"
          >
            {{ savingExpiry ? t('common.loading') : t('common.save') }}
          </button>
          <button type="button" class="fh-btn-text" :disabled="savingExpiry" @click="cancelEditExpiry">
            {{ t('common.cancel') }}
          </button>
        </div>
      </div>

      <!-- The people it was sent to. The API names them only to a viewer who
           may see the full roster; a recipient gets none. -->
      <div
        v-if="share.recipient_users && share.recipient_users.length > 0"
        class="recipient-groups"
        data-testid="recipient-people"
      >
        <span class="group-eyebrow">{{ t('share_detail.targeted_people') }}</span>
        <span v-for="p in share.recipient_users" :key="p.id" class="group-chip">
          ◆ {{ p.label }}
          <span v-if="p.role" class="inbox-flag fh-mono">{{ t(`account.role.${p.role}`) }}</span>
        </span>
      </div>

      <div v-if="share.recipient_groups.length > 0" class="recipient-groups">
        <span class="group-eyebrow">{{ t('share_detail.targeted_groups') }}</span>
        <span v-for="g in share.recipient_groups" :key="g.id" class="group-chip">◇ {{ g.name }}</span>
      </div>

      <!-- Addresses with no account the public link was mailed to. The API only
           sends them to a viewer who may see the full roster. -->
      <div
        v-if="share.external_recipients && share.external_recipients.length > 0"
        class="recipient-groups"
        data-testid="external-recipients"
      >
        <span class="group-eyebrow">{{ t('share_detail.external_recipients') }}</span>
        <span v-for="r in share.external_recipient_status ?? []" :key="r.email" class="group-chip">
          ↗ {{ r.email }}
          <span class="inbox-flag fh-mono">{{ t(LINK_STATUS_KEY[r.link_status]) }}</span>
        </span>
      </div>

      <div v-if="share.message" class="message">{{ share.message }}</div>

      <!-- Share-approval (v1.24.0): owner banners + approver actions. -->
      <div v-if="isOwner && share.state === 'pending_approval'" class="approval-box">
        <p class="fh-notice" data-tone="info">
          {{ t('approvals.pending_owner_banner') }}
        </p>
        <button type="button" class="fh-btn-text" @click="onDiscard">
          {{ t('approvals.discard_cta') }}
        </button>
      </div>

      <div v-if="isOwner && share.state === 'rejected'" class="approval-box">
        <p class="fh-notice" role="alert" data-tone="error">
          {{ t('approvals.rejected_owner_banner') }}
        </p>
        <p v-if="share.rejection_reason" class="reject-reason">
          <span class="fh-kv-label">{{ t('approvals.reason_label') }}</span>
          {{ share.rejection_reason }}
        </p>
        <div class="approver-buttons">
          <button type="button" class="fh-btn" :disabled="resubmitting" @click="onResubmit">
            {{ resubmitting ? t('common.loading') : t('approvals.resubmit_cta') }}
          </button>
          <button type="button" class="fh-btn-text" @click="onDiscard">
            {{ t('approvals.discard_cta') }}
          </button>
        </div>
      </div>

      <!-- Files appended AFTER this share was approved. The share itself is
           live and its approved files keep flowing; only these wait, so this is
           a decision of its own rather than a re-run of approve/reject. -->
      <div v-if="addedAwaitingReview > 0" class="approval-box">
        <p class="fh-notice" data-tone="warn">
          {{ t('approvals.added_files_banner', { count: addedAwaitingReview }, addedAwaitingReview) }}
        </p>
        <!-- The share's public link is live: releasing these puts them behind
             it at once, so whoever decides is warned, as when approving a held
             share (B3-11). The sender, who decides nothing, is not. -->
        <p v-if="canDecideAdded && share.public_link_summary" class="fh-notice" data-tone="warn">
          {{
            share.public_link_summary.has_password
              ? t('approvals.added_files_public_link_warning_password')
              : t('approvals.added_files_public_link_warning')
          }}
        </p>
        <div v-if="canDecideAdded && !showDiscardAddedForm" class="approver-buttons">
          <button type="button" class="fh-btn" :disabled="decidingAdded" @click="onDecideAdded(true)">
            {{ decidingAdded ? t('common.loading') : t('approvals.added_files_approve_cta') }}
          </button>
          <button
            type="button"
            class="fh-btn-ghost fh-btn"
            :disabled="decidingAdded"
            @click="showDiscardAddedForm = true"
          >
            {{ t('approvals.added_files_reject_cta') }}
          </button>
        </div>
        <form
          v-else-if="canDecideAdded"
          class="reject-form"
          data-testid="discard-added-form"
          @submit.prevent="onDecideAdded(false)"
        >
          <p class="fh-field-help">{{ t('approvals.added_files_reject_help') }}</p>
          <label class="fh-field">
            <span class="fh-field-label">{{ t('approvals.reason_label') }}</span>
            <textarea
              v-model="rejectReason"
              class="fh-field-input"
              rows="3"
              maxlength="1000"
              :placeholder="t('approvals.reason_placeholder')"
            />
          </label>
          <div class="approver-buttons">
            <button type="submit" class="fh-btn-danger fh-btn" :disabled="decidingAdded">
              {{ decidingAdded ? t('common.loading') : t('approvals.added_files_confirm_reject_cta') }}
            </button>
            <button
              type="button"
              class="fh-btn-ghost fh-btn"
              :disabled="decidingAdded"
              @click="showDiscardAddedForm = false"
            >
              {{ t('common.cancel') }}
            </button>
          </div>
        </form>
      </div>

      <div v-if="share.viewer_can_approve && share.state === 'pending_approval'" class="approval-box approver-actions">
        <!-- A public link attached to a pending share is inert now and live the
             instant this button is pressed. Approving is what publishes it, so
             it has to be on screen at the moment of the decision. -->
        <p v-if="share.public_link_summary" class="fh-notice" data-tone="warn">
          {{
            share.public_link_summary.has_password
              ? t('approvals.public_link_warning_password')
              : t('approvals.public_link_warning')
          }}
        </p>
        <p class="fh-field-help">{{ t('approvals.decide_help') }}</p>
        <div v-if="!showRejectForm" class="approver-buttons">
          <button type="button" class="fh-btn" :disabled="approving" @click="onApprove">
            {{ approving ? t('common.loading') : t('approvals.approve_cta') }}
          </button>
          <button type="button" class="fh-btn-ghost fh-btn" @click="showRejectForm = true">
            {{ t('approvals.reject_cta') }}
          </button>
        </div>
        <form v-else class="reject-form" @submit.prevent="onReject">
          <label class="fh-field">
            <span class="fh-field-label">{{ t('approvals.reason_label') }}</span>
            <textarea
              v-model="rejectReason"
              class="fh-field-input"
              rows="3"
              maxlength="1000"
              :placeholder="t('approvals.reason_placeholder')"
            />
          </label>
          <div class="approver-buttons">
            <button type="submit" class="fh-btn-danger fh-btn" :disabled="rejecting">
              {{ rejecting ? t('common.loading') : t('approvals.confirm_reject_cta') }}
            </button>
            <button type="button" class="fh-btn-ghost fh-btn" :disabled="rejecting" @click="showRejectForm = false">
              {{ t('common.cancel') }}
            </button>
          </div>
        </form>
      </div>

      <hr class="fh-rule" />

      <div class="files-head">
        <h2 class="files-h2">{{ t('share_detail.files_heading', { n: share.files.length }) }}</h2>
        <button
          v-if="canDownloadZip"
          type="button"
          class="fh-btn-text edit-link"
          :disabled="downloadingZip"
          @click="onDownloadZip"
        >
          {{ downloadingZip ? t('common.loading') : t('share_detail.download_all_zip') }}
        </button>
        <button
          v-if="isOwner && share.state === 'active' && !showAddFiles"
          type="button"
          class="fh-btn-text edit-link"
          data-testid="add-files-toggle"
          @click="startAddFiles"
        >
          {{ t('share_detail.add_files') }}
        </button>
      </div>

      <div v-if="showAddFiles" class="edit-expiry-panel add-files-panel">
        <p v-if="replacing" class="fh-notice" data-tone="info" data-testid="replace-note">
          {{ t('share_detail.replace_note', { name: replacing.original_filename }) }}
        </p>
        <FileUploadArea
          :items="addUpload.items.value"
          :disabled="addingBusy"
          @add="addUpload.add"
          @remove="addUpload.remove"
          @retry="addUpload.retry"
        />
        <label class="notify-row">
          <input v-model="notifyOnAdd" type="checkbox" />
          <span class="toggle-name">{{ t('share_detail.add_files_notify') }}</span>
        </label>
        <p
          v-if="addBlockedByMaintenance"
          id="add-files-blocked"
          class="fh-notice"
          data-tone="warn"
          data-testid="add-files-blocked"
        >
          {{ t('share_create.blockers.maintenance') }}
        </p>
        <div class="edit-expiry-actions">
          <button
            type="button"
            class="fh-btn"
            data-testid="add-files-submit"
            :disabled="
              addingBusy || addUpload.isActive.value || addUpload.items.value.length === 0 || addBlockedByMaintenance
            "
            :aria-describedby="addBlockedByMaintenance ? 'add-files-blocked' : undefined"
            @click="onUploadAdded"
          >
            {{ addingBusy || addUpload.isActive.value ? t('common.loading') : t('share_detail.add_files_cta') }}
          </button>
          <button
            type="button"
            class="fh-btn-text"
            :disabled="addingBusy || addUpload.isActive.value"
            @click="cancelAddFiles"
          >
            {{ t('common.cancel') }}
          </button>
        </div>
      </div>

      <ul v-if="share.files.length > 0" class="files">
        <template v-for="group in fileGroups" :key="group.dir ?? ''">
          <li v-if="group.dir" class="folder-heading fh-mono">{{ group.dir }}/</li>
          <FileRow
            v-for="f in group.files"
            :key="f.id"
            :file="f"
            :can-delete="isOwner && f.state !== 'infected'"
            :can-replace="isOwner && share.state === 'active' && f.state === 'clean' && !showAddFiles"
            :ends-share="isLastFile ? (share.public_link_summary ? 'link' : 'share') : null"
            :no-fetch="!canFetchFiles"
            @deleted="onFileDeleted"
            @preview="openPreview"
            @replace="startReplace"
          />
        </template>
      </ul>
      <p v-else class="fh-field-help">{{ t('share_detail.empty') }}</p>

      <!-- Admins too: an approved share's owner is told to ask one for a link. -->
      <PublicLinkPanel v-if="canManage && share.state === 'active'" :share-id="share.id" :not-owner="!isOwner" />

      <div v-if="canEnd && share.state === 'active'" class="owner-actions">
        <button type="button" class="fh-btn-danger fh-btn" :disabled="expiringNow" @click="onEndShare">
          {{ expiringNow ? t('common.loading') : t('share_detail.end_share_cta') }}
        </button>
      </div>
    </template>

    <FilePreviewModal
      :open="previewOpen"
      :file="previewFile"
      :url="previewUrl"
      @close="closePreview"
      @download="onPreviewDownload"
    />
  </div>
</template>

<style scoped>
.loading {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-md);
  padding: var(--fh-space-5) 0;
}

.id-token {
  background: var(--fh-paper-raised);
  padding: 1px 6px;
  border-radius: var(--fh-radius-sm);
  letter-spacing: 0.06em;
}

.subject {
  margin-top: var(--fh-space-2);
}

.meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: var(--fh-space-4);
  align-items: center;
  margin: var(--fh-space-3) 0;
}

.message {
  background: var(--fh-paper-raised);
  border-left: 2px solid var(--fh-hairline-strong);
  padding: var(--fh-space-3) var(--fh-space-4);
  margin: var(--fh-space-3) 0;
  white-space: pre-wrap;
  line-height: 1.6;
  color: var(--fh-ink-soft);
}

.recipient-groups {
  display: flex;
  flex-wrap: wrap;
  gap: var(--fh-space-2);
  align-items: center;
  margin: var(--fh-space-2) 0;
}

.group-eyebrow {
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  text-transform: uppercase;
  letter-spacing: 0.1em;
  color: var(--fh-subtle);
}

.group-chip {
  display: inline-flex;
  align-items: center;
  gap: var(--fh-space-1);
  padding: 2px var(--fh-space-2);
  background: var(--fh-paper-raised);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  font-size: var(--fh-text-body-sm);
  color: var(--fh-ink);
}

.inbox-flag {
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-accent);
}

.files-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--fh-space-3);
}

.files-h2 {
  font-family: var(--fh-font-display);
  font-size: 1.5rem;
  font-weight: 400;
  letter-spacing: -0.01em;
  margin: var(--fh-space-3) 0;
}

.add-files-panel {
  max-width: none;
}

.notify-row {
  display: flex;
  align-items: center;
  gap: var(--fh-space-2);
  font-size: var(--fh-text-body-sm);
  color: var(--fh-ink-soft);
}

.files {
  list-style: none;
  margin: 0;
  padding: 0;
  border-top: var(--fh-border);
}

/* Folder uploads: a share's files arrive top level first, then by folder;
     each folder gets one heading row and its files keep their leaf names. */
.folder-heading {
  padding: var(--fh-space-3) 0 var(--fh-space-1);
  border-bottom: var(--fh-border);
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-subtle);
  overflow-wrap: anywhere;
}

.owner-actions {
  margin-top: var(--fh-space-5);
  display: flex;
  justify-content: flex-end;
  gap: var(--fh-space-3);
}

.edit-link {
  margin-left: var(--fh-space-2);
  font-size: var(--fh-text-mono-sm);
}

.edit-expiry-panel {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
  margin-top: var(--fh-space-3);
  padding: var(--fh-space-3);
  border: 1px solid var(--fh-rule);
  border-radius: var(--fh-radius-sm);
  max-width: 480px;
}

.edit-expiry-actions {
  display: flex;
  gap: var(--fh-space-3);
  align-items: baseline;
}

.approval-box {
  margin: var(--fh-space-3) 0;
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
  align-items: flex-start;
}

.approver-buttons {
  display: flex;
  gap: var(--fh-space-3);
  align-items: center;
}

.reject-reason {
  background: var(--fh-paper-raised);
  border-left: 2px solid var(--fh-hairline-strong);
  padding: var(--fh-space-2) var(--fh-space-3);
  margin: 0;
}

.reject-form {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
  width: 100%;
  max-width: 480px;
}
</style>
