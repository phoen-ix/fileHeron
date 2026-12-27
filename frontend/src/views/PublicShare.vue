<script setup lang="ts">
/* /d/:token - anonymous landing page for a public share. No auth, no
 * Pinia. Light editorial framing - this is what a recipient sees,
 * potentially someone less technical than the senders, so the feel
 * leans calm and unsurprising. */
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';

import { fetchPublicShare, getPublicDownloadUrl, publicPreviewUrl, unlockPublicShare } from '@/api/publicLinks';
import BrandLogo from '@/components/BrandLogo.vue';
import PoweredBy from '@/components/PoweredBy.vue';
import FilePreviewModal from '@/components/FilePreviewModal.vue';
import { useApiError } from '@/composables/useApiError';
import { useSiteDateFormat } from '@/composables/useSiteDateFormat';
import { useSiteStore } from '@/stores/site';
import type { PublicShareFile, PublicShareResponse } from '@/types/api';
import { formatBytes } from '@/utils/bytes';
import { afterReadyLabel } from '@/utils/duration';
import { groupByFolder } from '@/utils/folders';
import { previewKind } from '@/utils/preview';
import { asEnvelope } from '@/api/client';

const route = useRoute();
const i18n = useI18n();
const { t } = i18n;
const { describe } = useApiError();
const site = useSiteStore();

const showBrand = computed(() => site.branding.show_public);
const showLogo = computed(() => showBrand.value && !!site.branding.logo_url);

const share = ref<PublicShareResponse | null>(null);
const fileGroups = computed(() => groupByFolder(share.value?.files ?? []));
const loading = ref(true);
const errorMsg = ref<string | null>(null);
const errorDetail = ref<string | null>(null);

const password = ref('');
const unlocking = ref(false);
const unlockError = ref<string | null>(null);

const token = computed(() => String(route.params.token));

/** This page's own wording for a refusal (public_share.errors), else the
 *  app-wide one (errors.*), else the server's text. Looking up only the first
 *  showed the server's English sentence on a German page for a code errors.*
 *  already translates (PUBLIC_LINK_RATE_LIMITED, SCAN_IN_PROGRESS, ...). */
function ownMessage(err: unknown): string | null {
  const code = asEnvelope(err)?.code;
  if (!code) return null;
  const key = `public_share.errors.${code}`;
  return i18n.te(key) ? t(key) : null;
}

function explain(err: unknown, fallbackKey: string): string {
  if (!asEnvelope(err)) return t(fallbackKey);
  return ownMessage(err) ?? describe(err);
}

async function load() {
  loading.value = true;
  errorMsg.value = null;
  errorDetail.value = null;
  try {
    const { data } = await fetchPublicShare(token.value);
    share.value = data;
  } catch (err: unknown) {
    // The heading says it when this page has words for the code; otherwise it
    // is the generic heading and the line under it gives the reason. The
    // server's own sentence under a translated heading was English on a
    // German page.
    const own = ownMessage(err);
    errorMsg.value = own ?? t('public_share.errors.generic');
    errorDetail.value = own || !asEnvelope(err) ? null : describe(err);
  } finally {
    loading.value = false;
  }
}

async function onUnlock() {
  unlockError.value = null;
  unlocking.value = true;
  try {
    await unlockPublicShare(token.value, password.value);
    password.value = '';
    await load();
  } catch (err: unknown) {
    unlockError.value = explain(err, 'public_share.errors.unlock_failed');
  } finally {
    unlocking.value = false;
  }
}

const { formatExpiry } = useSiteDateFormat();

function fileEnabled(state: string): boolean {
  // `ready_unscanned` is NOT downloadable: the backend answers 425
  // SCAN_IN_PROGRESS for it, always. Offering an enabled link produced a
  // download that could only fail, on the one page whose visitor has no
  // account, no error log and no way to tell a transient failure from a
  // permanent one - next to a pill that already says "scanning"
  // (audit 2026-07-30, fe-correct-7 / flow-publiclink-6).
  return state === 'clean';
}

// In-browser preview (gated on the global admin switch + a supported type +
// clean state that clamd actually read: an av_unscanned file is refused 409
// FILE_NOT_SCANNED, and the modal would show that JSON envelope). The
// cookie-scoped URL is built synchronously - no token mint.
const previewOpen = ref(false);
const previewFile = ref<PublicShareFile | null>(null);
const previewUrl = ref<string | null>(null);

function canPreview(f: PublicShareFile): boolean {
  return !!share.value?.preview_enabled && f.state === 'clean' && !f.av_unscanned && previewKind(f.mime_type) !== null;
}

function openPreview(f: PublicShareFile) {
  previewFile.value = f;
  previewUrl.value = publicPreviewUrl(token.value, f.id);
  previewOpen.value = true;
}

function closePreview() {
  previewOpen.value = false;
  previewFile.value = null;
  previewUrl.value = null;
}

function onPreviewDownload() {
  if (previewFile.value) void startDownload(previewFile.value.id);
}

/* A download is charged, so the page links to none: a mail link scanner
 * fetches every URL a mailed page links to, and on 2026-11-20 one spent a
 * two-download link before its recipient had seen the mail. A click asks the
 * server for a short-lived URL and only then navigates to it. A refusal (a
 * spent link, a file still being scanned) is said here on the page, where the
 * old `<a href>` could only fail in the browser's download shelf. */
const downloading = ref<string | null>(null);
const downloadError = ref<string | null>(null);

async function startDownload(fileId: string | null) {
  downloadError.value = null;
  downloading.value = fileId ?? 'zip';
  try {
    const { data } = await getPublicDownloadUrl(token.value, fileId);
    window.location.href = data.url;
    void refreshAfterDownload();
  } catch (err: unknown) {
    await load();
    downloadError.value = explain(err, 'public_share.errors.generic');
  } finally {
    downloading.value = null;
  }
}

/** Re-read the link after a download starts.
 *
 * The navigation to the bytes cannot report a failure: the browser shelf says
 * "Failed" and the page is unchanged. So a link with `download_limit=1` over two files
 * kept saying "1 download left" and kept offering the second file and the ZIP
 * after the first click spent the budget, and clicking again produced a silent
 * 410 with nothing on screen to explain it. Refreshing the metadata makes the
 * page say what the server now believes - the remaining count, and the
 * exhausted/expired banner from `load()`'s own error handling (audit #2). */
async function refreshAfterDownload() {
  await new Promise((r) => window.setTimeout(r, 1200));
  await load();
}

// Bulk-ZIP includes only `clean` files; offer it when there's ≥1 and the
// link's download budget isn't spent.
const canDownloadZip = computed(
  () =>
    !!share.value &&
    share.value.files.some((f) => f.state === 'clean') &&
    (share.value.downloads_remaining === null || share.value.downloads_remaining > 0),
);

onMounted(load);
</script>

<template>
  <div class="fh-prose public-share">
    <div v-if="showLogo" class="public-brand">
      <BrandLogo
        :src="site.branding.logo_url as string"
        :alt="site.appName"
        :link-url="site.branding.link_url"
        size="sm"
      />
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>

    <div v-else-if="errorMsg" class="error-state">
      <span class="fh-eyebrow">{{ site.appName }}</span>
      <h1 class="fh-display-md">{{ errorMsg }}</h1>
      <p v-if="errorDetail" class="fh-field-help">{{ errorDetail }}</p>
    </div>

    <template v-else-if="share">
      <span class="fh-eyebrow fh-rise" data-stagger="1">{{ site.appName }}</span>
      <h1 class="fh-display fh-rise" data-stagger="2">
        {{ share.subject || t('public_share.no_subject') }}
      </h1>

      <p class="fh-rise expires-line" data-stagger="2">
        <span class="fh-kv-label">{{ t('public_share.expires') }}</span>
        <span class="fh-kv-value fh-mono">{{
          share.expires_in_sec ? afterReadyLabel(share.expires_in_sec, t) : formatExpiry(share.expires_at)
        }}</span>
      </p>

      <p v-if="share.message" class="message fh-rise" data-stagger="3">
        {{ share.message }}
      </p>

      <hr class="fh-rule" />

      <form
        v-if="share.requires_password && !share.unlocked"
        class="unlock-form fh-rise"
        data-stagger="3"
        @submit.prevent="onUnlock"
      >
        <label class="fh-field">
          <span class="fh-field-label">{{ t('public_share.password_label') }}</span>
          <input v-model="password" class="fh-field-input" type="password" autocomplete="off" required autofocus />
        </label>
        <p class="fh-field-help">{{ t('public_share.password_help') }}</p>
        <div v-if="unlockError" class="fh-notice" role="alert" data-tone="error">
          {{ unlockError }}
        </div>
        <button class="fh-btn" :disabled="unlocking || !password">
          {{ unlocking ? t('common.loading') : t('public_share.unlock') }}
        </button>
      </form>

      <div v-else class="files-section fh-rise" data-stagger="3">
        <h2 class="files-h2">
          {{ t('public_share.files_heading', { n: share.files.length }) }}
        </h2>
        <p v-if="share.downloads_remaining !== null" class="fh-field-help downloads-remaining">
          {{ t('public_share.downloads_remaining', { n: share.downloads_remaining }, share.downloads_remaining) }}
        </p>

        <p v-if="downloadError" class="fh-field-error" role="alert">{{ downloadError }}</p>

        <button
          v-if="canDownloadZip"
          type="button"
          class="fh-btn-text zip-all"
          :disabled="downloading !== null"
          @click="startDownload(null)"
        >
          {{ t('public_share.download_all_zip') }} <span aria-hidden="true">↓</span>
        </button>

        <ul class="files">
          <template v-for="group in fileGroups" :key="group.dir ?? ''">
            <li v-if="group.dir" class="folder-heading fh-mono">{{ group.dir }}/</li>
            <li v-for="f in group.files" :key="f.id" class="file-row" :data-state="f.state">
              <div class="meta">
                <div class="filename" :title="f.original_filename">{{ f.original_filename }}</div>
                <div class="sub fh-mono">{{ formatBytes(f.size_bytes) }}</div>
              </div>
              <div class="state-cell">
                <span v-if="f.state === 'ready_unscanned'" class="fh-pill" data-state="warn">
                  {{ t('public_share.scanning') }}
                </span>
                <span v-else-if="f.state === 'infected'" class="fh-pill" data-state="danger">
                  {{ t('public_share.infected') }}
                </span>
                <!-- A file too large for clamd to read is served without a real
                     verdict. The signed-in file list has shown this since v2.2.0;
                     the public page never did, so an anonymous recipient - the
                     one person who cannot ask the sender about it - saw nothing
                     distinguishing it from a scanned file. schemas/public_link.py
                     claimed otherwise in its own comment. -->
                <span
                  v-else-if="f.av_unscanned"
                  class="fh-pill"
                  data-state="warn"
                  :title="t('files.av_unscanned_hint')"
                >
                  {{ t('files.av_unscanned') }}
                </span>
              </div>
              <div class="action">
                <!-- Two actions, two targets: they ran together as one underlined
                     word 23 px high ("VorschauHerunterladen"), which on a phone
                     is one small target for two different things. -->
                <button
                  v-if="canPreview(f)"
                  type="button"
                  class="fh-btn-text file-action"
                  data-testid="public-preview"
                  @click="openPreview(f)"
                >
                  {{ t('file_preview.open') }}
                </button>
                <button
                  v-if="fileEnabled(f.state)"
                  type="button"
                  class="fh-btn fh-btn-ghost file-action"
                  data-testid="public-download"
                  :disabled="downloading !== null"
                  @click="startDownload(f.id)"
                >
                  {{ t('public_share.download') }} <span aria-hidden="true">↓</span>
                </button>
              </div>
            </li>
          </template>
        </ul>
      </div>
    </template>

    <FilePreviewModal
      :open="previewOpen"
      :file="previewFile"
      :url="previewUrl"
      @close="closePreview"
      @download="onPreviewDownload"
    />
    <PoweredBy />
  </div>
</template>

<style scoped>
.public-share {
  max-width: 720px;
  padding-top: var(--fh-space-6);
  padding-bottom: var(--fh-space-6);
}

.public-brand {
  display: flex;
  align-items: center;
  gap: var(--fh-space-2);
  margin-bottom: var(--fh-space-5);
}

.loading {
  color: var(--fh-subtle);
  padding: var(--fh-space-5) 0;
}

.error-state {
  text-align: center;
  padding: var(--fh-space-6) 0;
}

.expires-line {
  display: inline-flex;
  align-items: baseline;
  gap: var(--fh-space-2);
  color: var(--fh-subtle);
}

.message {
  background: var(--fh-paper-raised);
  border-left: 2px solid var(--fh-hairline-strong);
  padding: var(--fh-space-3) var(--fh-space-4);
  white-space: pre-wrap;
  line-height: 1.6;
  color: var(--fh-ink-soft);
}

.unlock-form {
  max-width: 420px;
}

.files-section {
  margin-top: var(--fh-space-3);
}

.files-h2 {
  font-family: var(--fh-font-display);
  font-size: 1.5rem;
  font-weight: 400;
  margin: var(--fh-space-3) 0;
}

.downloads-remaining {
  margin-bottom: var(--fh-space-3);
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

.file-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  gap: var(--fh-space-3);
  align-items: center;
  padding: var(--fh-space-3) 0;
  border-bottom: var(--fh-border);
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
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-subtle);
  margin-top: 2px;
}

.action {
  display: flex;
  justify-content: flex-end;
  align-items: center;
  gap: var(--fh-space-4);
}

/* A height a thumb can hit, each on its own. */
.file-action {
  min-height: 44px;
  white-space: nowrap;
}

@media (max-width: 720px) {
  .file-row {
    grid-template-columns: 1fr;
  }
  .action {
    justify-content: flex-start;
  }
}
</style>
