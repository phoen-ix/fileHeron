<template>
  <section class="public-link-panel">
    <header class="panel-header">
      <h3>{{ t('public_link.title') }}</h3>
      <span v-if="active" class="fh-pill" data-state="active">
        {{ t('public_link.active') }}
      </span>
    </header>

    <p class="fh-field-help intro">{{ t('public_link.intro') }}</p>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>

    <!-- Only PUBLIC_LINK_NOT_FOUND means "no link": a 502 or a timeout used to
         render the create form over a live link, whose create then answered
         PUBLIC_LINK_EXISTS with nothing to copy or revoke. -->
    <div v-else-if="loadError" class="fh-notice" role="alert" data-tone="error" data-testid="public-link-load-error">
      {{ loadError }}
      <button type="button" class="fh-btn-text" @click="load">{{ t('common.retry') }}</button>
    </div>

    <!-- The URL is shown here for as long as the link lives: the token is
         stored encrypted precisely so its owner can copy it again. A link is
         not a one-time secret like an API token, so there is no "copy it now,
         it won't be shown again" step after creating one. -->
    <div v-else-if="active" class="active-card">
      <div v-if="active.url" class="url-row">
        <span class="kv-label">{{ t('public_link.url_label') }}</span>
        <pre class="url fh-mono">{{ active.url }}</pre>
        <button type="button" class="fh-btn-text" @click="copyActiveUrl">
          {{ copied ? t('public_link.url_copied') : t('public_link.url_copy') }}
        </button>
      </div>
      <p v-else class="fh-field-help token-note">
        {{ t('public_link.url_legacy_hint') }}
      </p>
      <!-- A readable address beside the random one. It can be guessed, which
           the editor says where the name is typed. -->
      <div v-if="active.named_url && !editingName" class="url-row" data-testid="public-link-named">
        <span class="kv-label">{{ t('public_link.name_label') }}</span>
        <pre class="url fh-mono">{{ active.named_url }}</pre>
        <button type="button" class="fh-btn-text" @click="copyNamedUrl">
          {{ copiedNamed ? t('public_link.url_copied') : t('public_link.url_copy') }}
        </button>
        <button type="button" class="fh-btn-text" data-testid="public-link-edit-name" @click="startEditName">
          {{ t('public_link.name_change') }}
        </button>
      </div>
      <div v-else-if="!editingName" class="name-offer">
        <button type="button" class="fh-btn-text" data-testid="public-link-edit-name" @click="startEditName">
          {{ t('public_link.name_add') }}
        </button>
      </div>
      <div v-if="editingName" class="limit-editor" data-testid="public-link-name-editor">
        <label class="fh-field">
          <span class="fh-field-label">{{ t('public_link.name_field') }}</span>
          <input
            v-model="nameValue"
            class="fh-field-input fh-field-mono"
            type="text"
            maxlength="200"
            autocomplete="off"
            spellcheck="false"
            :placeholder="t('public_link.name_placeholder')"
          />
          <span class="fh-field-help">{{ t('public_link.name_help') }}</span>
        </label>
        <p class="fh-notice" data-tone="info" data-testid="public-link-name-warning">
          {{ t('public_link.name_warning') }}
        </p>
        <div class="actions">
          <button type="button" class="fh-btn" :disabled="savingName || nameValue.trim().length < 3" @click="saveName">
            {{ savingName ? t('common.loading') : t('common.save') }}
          </button>
          <button
            v-if="active.slug"
            type="button"
            class="fh-btn-text"
            :disabled="savingName"
            data-testid="public-link-remove-name"
            @click="removeName"
          >
            {{ t('public_link.name_remove') }}
          </button>
          <button type="button" class="fh-btn-text" :disabled="savingName" @click="editingName = false">
            {{ t('common.cancel') }}
          </button>
        </div>
      </div>
      <div v-if="active.qr_svg" class="qr-section">
        <span class="kv-label">{{ t('public_link.qr_label') }}</span>
        <!-- eslint-disable-next-line vue/no-v-html -- server-rendered, deterministic QR SVG (no user input) -->
        <div class="qr-svg" v-html="active.qr_svg" />
        <button type="button" class="fh-btn-text" @click="downloadQr(active.qr_svg)">
          {{ t('public_link.qr_download') }}
        </button>
      </div>
      <div class="kvs">
        <div class="kv">
          <span class="kv-label">{{ t('public_link.password') }}</span>
          <span class="kv-value">
            {{ active.has_password ? t('public_link.password_set') : t('public_link.password_none') }}
          </span>
        </div>
        <div class="kv">
          <span class="kv-label">{{ t('public_link.limit') }}</span>
          <span class="kv-value fh-mono">
            {{
              active.download_limit
                ? t('public_link.limit_value', {
                    used: active.download_limit - (active.downloads_remaining ?? 0),
                    total: active.download_limit,
                  })
                : t('public_link.limit_none')
            }}
          </span>
          <button
            v-if="!editingLimit"
            type="button"
            class="fh-btn-text"
            data-testid="public-link-edit-limit"
            @click="startEditLimit"
          >
            {{ t('public_link.edit_limit') }}
          </button>
        </div>
        <!-- With or without a limit: an unlimited link, the usual newsletter
             link, showed its owner no number at all. -->
        <div v-if="active.download_count !== undefined" class="kv" data-testid="public-link-count">
          <span class="kv-label">{{ t('public_link.count_label') }}</span>
          <span class="kv-value fh-mono">{{
            t('public_link.count_value', { n: active.download_count }, active.download_count)
          }}</span>
        </div>
        <div v-if="active.locked_until" class="kv">
          <span class="kv-label">{{ t('public_link.locked') }}</span>
          <span class="kv-value locked">
            {{ t('public_link.locked_until', { when: formatDate(active.locked_until) }) }}
          </span>
        </div>
        <div class="kv">
          <span class="kv-label">{{ t('public_link.notify') }}</span>
          <span class="kv-value">
            {{ active.notify_on_download ? t('common.yes') : t('common.no') }}
          </span>
        </div>
      </div>
      <div v-if="editingLimit" class="limit-editor">
        <label class="checkbox">
          <input v-model="limitClear" type="checkbox" />
          <span class="cb-label">{{ t('public_link.limit_clear') }}</span>
        </label>
        <label v-if="!limitClear" class="fh-field">
          <span class="fh-field-label">{{ t('public_link.limit_new_label') }}</span>
          <input v-model.number="limitValue" class="fh-field-input fh-field-mono" type="number" min="1" max="100000" />
          <span class="fh-field-help">{{ t('public_link.limit_edit_help') }}</span>
        </label>
        <div class="actions">
          <button
            type="button"
            class="fh-btn"
            :disabled="savingLimit || (!limitClear && !(limitValue && limitValue > 0))"
            @click="saveLimit"
          >
            {{ savingLimit ? t('common.loading') : t('common.save') }}
          </button>
          <button type="button" class="fh-btn-text" :disabled="savingLimit" @click="editingLimit = false">
            {{ t('common.cancel') }}
          </button>
        </div>
      </div>
      <div class="actions">
        <button type="button" class="fh-btn-danger fh-btn" :disabled="revoking" @click="onRevoke">
          {{ revoking ? t('common.loading') : t('public_link.revoke') }}
        </button>
      </div>
    </div>

    <form v-else class="create-form" @submit.prevent="onCreate">
      <label class="fh-field">
        <span class="fh-field-label">{{ t('public_link.password_label') }}</span>
        <input
          v-model="newPassword"
          class="fh-field-input"
          type="password"
          autocomplete="new-password"
          :placeholder="t('public_link.password_placeholder')"
        />
        <span class="fh-field-help">{{ t('public_link.password_help') }}</span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('public_link.limit_label') }}</span>
        <input
          v-model.number="newLimit"
          class="fh-field-input fh-field-mono"
          type="number"
          min="1"
          max="100000"
          :placeholder="t('public_link.limit_placeholder')"
        />
        <span class="fh-field-help">{{ t('public_link.limit_help') }}</span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('public_link.name_field') }}</span>
        <input
          v-model="newName"
          class="fh-field-input fh-field-mono"
          type="text"
          maxlength="200"
          autocomplete="off"
          spellcheck="false"
          :placeholder="t('public_link.name_placeholder')"
          data-testid="public-link-new-name"
        />
        <span class="fh-field-help">{{ t('public_link.name_help') }} {{ t('public_link.name_warning') }}</span>
      </label>

      <label class="checkbox">
        <input v-model="newNotify" type="checkbox" />
        <span>
          <span class="cb-label">{{
            notOwner ? t('public_link.notify_label_owner') : t('public_link.notify_label')
          }}</span>
          <span class="cb-help">{{
            notOwner ? t('public_link.notify_help_owner') : t('public_link.notify_help')
          }}</span>
        </span>
      </label>

      <div v-if="errorMsg" class="fh-notice" role="alert" data-tone="error">{{ errorMsg }}</div>
      <div class="actions">
        <button type="submit" class="fh-btn" :disabled="creating">
          {{ creating ? t('common.loading') : t('public_link.create_submit') }}
        </button>
      </div>
    </form>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { asEnvelope } from '@/api/client';
import { createPublicLink, getPublicLink, namePublicLink, revokePublicLink, updatePublicLink } from '@/api/publicLinks';
import { useApiError } from '@/composables/useApiError';
import { useSiteDateFormat } from '@/composables/useSiteDateFormat';
import { useCopyToClipboard } from '@/composables/useCopyToClipboard';
import { useUiStore } from '@/stores/ui';
import type { PublicLinkResponse } from '@/types/api';

const props = defineProps<{
  shareId: string;
  /** An admin managing someone else's share: its download notices go to the owner. */
  notOwner?: boolean;
}>();

const { t } = useI18n();
const { describe } = useApiError();
const { formatDate } = useSiteDateFormat();
const ui = useUiStore();

const active = ref<PublicLinkResponse | null>(null);
const loading = ref(true);
const creating = ref(false);
const revoking = ref(false);
const errorMsg = ref<string | null>(null);
const loadError = ref<string | null>(null);
const newPassword = ref('');
const newLimit = ref<number | null>(null);
const newNotify = ref(false);
const newName = ref('');
const { copy, copied } = useCopyToClipboard();
const { copy: copyNamed, copied: copiedNamed } = useCopyToClipboard();

async function load() {
  loading.value = true;
  loadError.value = null;
  try {
    const { data } = await getPublicLink(props.shareId);
    active.value = data;
  } catch (err) {
    active.value = null;
    if (asEnvelope(err)?.code !== 'PUBLIC_LINK_NOT_FOUND') loadError.value = describe(err);
  } finally {
    loading.value = false;
  }
}

async function onCreate() {
  errorMsg.value = null;
  creating.value = true;
  try {
    const { data } = await createPublicLink(props.shareId, {
      password: newPassword.value || null,
      download_limit: newLimit.value || null,
      notify_on_download: newNotify.value,
      slug: newName.value.trim() || null,
    });
    active.value = {
      id: data.id,
      url: data.url,
      qr_svg: data.qr_svg,
      named_url: data.named_url ?? null,
      slug: data.named_url ? data.named_url.slice(data.named_url.lastIndexOf('/') + 1) : null,
      download_count: 0,
      download_limit: data.download_limit,
      downloads_remaining: data.downloads_remaining,
      notify_on_download: data.notify_on_download,
      has_password: data.has_password,
      // The create response genuinely has neither - a link that was just made
      // is not locked and not revoked. (CreatePublicLinkResponse used to claim
      // it inherited both from PublicLinkResponse, which made this read like a
      // workaround; the type was the thing that was wrong.)
      locked_until: null,
      revoked_at: null,
      created_at: data.created_at,
    };
    newPassword.value = '';
    newLimit.value = null;
    newNotify.value = false;
    newName.value = '';
    ui.pushToast(t('public_link.created_toast'), 'success');
  } catch (err) {
    errorMsg.value = describe(err);
  } finally {
    creating.value = false;
  }
}

/* The link keeps its address: before v2.32.0 the only way to give it more
 * downloads was revoke + recreate, which killed the URL already mailed. */
const editingLimit = ref(false);
const limitValue = ref<number | null>(null);
const limitClear = ref(false);
const savingLimit = ref(false);

function startEditLimit() {
  limitValue.value = active.value?.download_limit ?? null;
  limitClear.value = false;
  editingLimit.value = true;
}

async function saveLimit() {
  savingLimit.value = true;
  try {
    const { data } = await updatePublicLink(props.shareId, {
      limit: limitValue.value,
      clear: limitClear.value,
    });
    active.value = data;
    editingLimit.value = false;
    ui.pushToast(t('public_link.limit_saved_toast'), 'success');
  } catch (err) {
    // errors.APPROVAL_REQUIRED says to ask for a link - this one exists.
    const refused = asEnvelope(err)?.code === 'APPROVAL_REQUIRED';
    ui.pushToast(refused ? t('public_link.limit_needs_admin') : describe(err), 'error');
  } finally {
    savingLimit.value = false;
  }
}

/* A readable address beside the random one. */
const editingName = ref(false);
const nameValue = ref('');
const savingName = ref(false);

function startEditName() {
  nameValue.value = active.value?.slug ?? '';
  editingName.value = true;
}

async function writeName(name: string | null) {
  savingName.value = true;
  try {
    const { data } = await namePublicLink(props.shareId, name);
    active.value = data;
    editingName.value = false;
    ui.pushToast(name === null ? t('public_link.name_removed_toast') : t('public_link.name_saved_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    savingName.value = false;
  }
}

const saveName = () => writeName(nameValue.value.trim());
const removeName = () => writeName(null);

async function copyNamedUrl() {
  if (active.value?.named_url) await copyNamed(active.value.named_url);
}

async function onRevoke() {
  if (!active.value) return;
  if (!(await ui.confirm({ message: t('public_link.revoke_confirm'), danger: true }))) return;
  revoking.value = true;
  try {
    await revokePublicLink(props.shareId);
    active.value = null;
    ui.pushToast(t('public_link.revoked_toast'), 'success');
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    revoking.value = false;
  }
}

async function copyToClipboard(text: string) {
  await copy(text);
}

async function copyActiveUrl() {
  if (active.value?.url) await copyToClipboard(active.value.url);
}

function downloadQr(svg: string | null | undefined) {
  if (!svg) return;
  const blobUrl = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }));
  const img = new Image();
  img.onload = () => {
    const size = 512;
    const canvas = document.createElement('canvas');
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext('2d');
    if (ctx) {
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, size, size);
      ctx.drawImage(img, 0, 0, size, size);
      const a = document.createElement('a');
      a.href = canvas.toDataURL('image/png');
      a.download = 'public-link-qr.png';
      a.click();
    }
    URL.revokeObjectURL(blobUrl);
  };
  img.onerror = () => {
    URL.revokeObjectURL(blobUrl);
  };
  img.src = blobUrl;
}

onMounted(load);
</script>

<style scoped>
.public-link-panel {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
  padding-top: var(--fh-space-4);
  border-top: var(--fh-border);
  margin-top: var(--fh-space-4);
}

.panel-header {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  gap: var(--fh-space-3);
}

.panel-header h3 {
  margin: 0;
  font-family: var(--fh-font-display);
  font-size: 1.5rem;
  font-weight: 400;
}

.intro {
  margin: 0 0 var(--fh-space-2);
  max-width: 60ch;
}

.loading {
  color: var(--fh-subtle);
  padding: var(--fh-space-3) 0;
}

.active-card,
.create-form {
  background: var(--fh-paper-raised);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  padding: var(--fh-space-4);
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-3);
}

.kvs {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: var(--fh-space-3);
}

.kv {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.kv-label {
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  text-transform: uppercase;
  letter-spacing: 0.1em;
  color: var(--fh-subtle);
}

.kv-value {
  font-size: var(--fh-text-body-md);
  color: var(--fh-ink);
}

.kv .fh-btn-text {
  align-self: flex-start;
}

.limit-editor {
  background: var(--fh-paper-raised);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  padding: var(--fh-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
}

.locked {
  color: var(--fh-danger);
}

.token-note {
  margin: 0;
}

.url-row {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-1);
  background: var(--fh-paper);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  padding: var(--fh-space-3);
}

.url-row .actions,
.url-row button {
  align-self: flex-start;
}

.url {
  background: var(--fh-paper);
  padding: var(--fh-space-3);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  font-size: var(--fh-text-mono-md);
  word-break: break-all;
  white-space: pre-wrap;
  margin: 0;
  user-select: all;
}

.checkbox {
  display: flex;
  gap: var(--fh-space-2);
  align-items: flex-start;
}

.cb-label {
  display: block;
}

.cb-help {
  display: block;
  font-size: var(--fh-text-body-sm);
  color: var(--fh-subtle);
}

.actions {
  display: flex;
  gap: var(--fh-space-3);
  margin-top: var(--fh-space-1);
}

.qr-section {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: var(--fh-space-2);
}

.qr-svg {
  width: 180px;
  max-width: 100%;
  background: #fff;
  padding: var(--fh-space-2);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
}

.qr-svg :deep(svg) {
  display: block;
  width: 100%;
  height: auto;
}
</style>
