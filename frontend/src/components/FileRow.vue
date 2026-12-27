<template>
  <li class="file-row" :data-state="file.state">
    <div class="meta">
      <div class="filename" :title="file.original_filename">
        {{ file.original_filename }}
      </div>
      <div class="sub">
        <span class="fh-mono size">{{ formatBytes(file.size_bytes) }}</span>
        <!-- The technical type and the checksum are for staff: a client who
             came for a file read "application/pdf · sha bff4968b…" beside it. -->
        <span v-if="file.mime_type && !isClient" class="fh-mono mime">{{ file.mime_type }}</span>
        <span v-if="file.sha256_hex && !isClient" class="fh-mono sha" :title="file.sha256_hex">
          sha {{ file.sha256_hex.slice(0, 8) }}…
        </span>
      </div>
    </div>
    <div class="state">
      <span class="fh-pill" :data-state="pillForFile(file.state)">
        {{ t(`files.state.${file.state}`) }}
      </span>
      <!-- Too large for clamd to scan: `state` is 'clean' so it downloads, but
           nothing ever inspected it. Say so rather than let the green pill
           imply a verdict that was never produced. -->
      <span v-if="file.av_unscanned" class="fh-pill" data-state="warn" :title="t('files.av_unscanned_hint')">
        {{ t('files.av_unscanned') }}
      </span>
    </div>
    <div class="actions">
      <button v-if="canPreview" type="button" class="fh-btn-text" @click="emit('preview', file)">
        {{ t('file_preview.open') }}
      </button>
      <button
        v-if="!noFetch && canDownload(file.state)"
        type="button"
        class="fh-btn-text"
        :disabled="downloading"
        @click="onDownload"
      >
        {{ downloading ? t('common.loading') : t('files.actions.download') }}
      </button>
      <button
        v-if="canReplace"
        type="button"
        class="fh-btn-text"
        data-testid="file-replace"
        @click="emit('replace', file)"
      >
        {{ t('files.actions.replace') }}
      </button>
      <button v-if="canDelete" type="button" class="fh-btn-text danger" :disabled="deleting" @click="onDelete">
        {{ deleting ? t('common.loading') : t('files.actions.delete') }}
      </button>
    </div>
  </li>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { deleteFile, getDownloadUrl } from '@/api/files';
import { useApiError } from '@/composables/useApiError';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import type { FileInShareResponse, FileState } from '@/types/api';
import { previewKind } from '@/utils/preview';
import { formatBytes } from '@/utils/bytes';

const props = defineProps<{
  file: FileInShareResponse;
  canDelete?: boolean;
  /** Offer "Replace": upload a new file and take this one away in one step. */
  canReplace?: boolean;
  /** Deleting this file ends the share (it is the last one) - and, when
   *  'link', the public link with it. The confirmation says so: deleting the
   *  only file of a newsletter share killed its link for good, unwarned. */
  endsShare?: 'share' | 'link' | null;
  /** The server will not hand this viewer the bytes (a spent download budget,
   *  an approver without content review): offer no Download or Preview. A
   *  negative flag, so a caller that passes nothing keeps them. */
  noFetch?: boolean;
}>();

const emit = defineEmits<{
  deleted: [fileId: string];
  preview: [file: FileInShareResponse];
  replace: [file: FileInShareResponse];
}>();

const { t } = useI18n();
const { describe } = useApiError();
const ui = useUiStore();
const auth = useAuthStore();
const isClient = computed(() => auth.user?.role === 'client');
const deleting = ref(false);
const downloading = ref(false);

// Preview only clean files clamd actually read (an av_unscanned one is
// refused 409 FILE_NOT_SCANNED by `file.assert_state_previewable`), of a
// supported type, and only while the admin global switch is on.
const canPreview = computed(
  () =>
    !props.noFetch &&
    auth.user?.file_preview_enabled !== false &&
    props.file.state === 'clean' &&
    !props.file.av_unscanned &&
    previewKind(props.file.mime_type) !== null,
);

async function onDownload() {
  downloading.value = true;
  try {
    const { data } = await getDownloadUrl(props.file.id);
    // Browser navigates to the signed URL; server's
    // Content-Disposition forces the download dialog. We don't
    // open a new tab - same-tab navigation lets the browser
    // re-use the existing connection and the page restores when
    // the download dialog appears.
    window.location.href = data.url;
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    downloading.value = false;
  }
}

function canDownload(state: FileState): boolean {
  // `ready_unscanned` is NOT downloadable: the backend answers 425
  // SCAN_IN_PROGRESS unconditionally. Offering the button anyway produced a
  // toast that contradicted the row's own green "Ready" pill, and the bulk ZIP
  // quietly handed over an archive missing those files (audit #2).
  return state === 'clean';
}

function pillForFile(state: FileState): 'active' | 'warn' | 'danger' | undefined {
  if (state === 'clean') return 'active';
  if (state === 'uploading' || state === 'ready_unscanned') return 'warn';
  if (state === 'infected') return 'danger';
  return undefined;
}

async function onDelete() {
  const message =
    props.endsShare === 'link'
      ? t('files.actions.delete_last_link_confirm')
      : props.endsShare === 'share'
        ? t('files.actions.delete_last_confirm')
        : t('files.actions.delete_confirm');
  if (!(await ui.confirm({ message, danger: true }))) return;
  deleting.value = true;
  try {
    await deleteFile(props.file.id);
    emit('deleted', props.file.id);
  } catch (err) {
    // There was no catch here at all: a server refusal (403, 409, a 500)
    // rejected silently, the spinner stopped, and the row stayed put - which
    // reads as "nothing happened" for a destructive action the user just
    // confirmed. The next thing they do is click it again (audit 2026-07-30,
    // fe-correct-8).
    ui.pushToast(describe(err), 'error');
  } finally {
    deleting.value = false;
  }
}
</script>

<style scoped>
.file-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  gap: var(--fh-space-3);
  align-items: center;
  padding: var(--fh-space-3) 0;
  border-bottom: var(--fh-border);
  list-style: none;
}

.meta {
  min-width: 0;
}

.filename {
  font-size: var(--fh-text-body-md);
  color: var(--fh-ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sub {
  display: flex;
  flex-wrap: wrap;
  gap: var(--fh-space-3);
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-subtle);
  margin-top: 2px;
}

.actions {
  display: flex;
  gap: var(--fh-space-3);
}

.fh-btn-text.danger {
  color: var(--fh-danger);
}

@media (max-width: 720px) {
  .file-row {
    grid-template-columns: 1fr;
    gap: var(--fh-space-1);
  }
}
</style>
