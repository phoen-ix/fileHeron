<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { fetchInboxNow, getImapSettings, testImap, updateImapSettings } from '@/api/admin';
import { asEnvelope } from '@/api/client';
import AdminPageHeader from '@/components/admin/AdminPageHeader.vue';
import StepUpDialog from '@/components/StepUpDialog.vue';
import { useApiError } from '@/composables/useApiError';
import { useTestStepUp } from '@/composables/useTestStepUp';
import { useUiStore } from '@/stores/ui';
import type { ImapSettingsResponse, ImapTestResponse } from '@/types/api';

const { t } = useI18n();
const { describe } = useApiError();
const ui = useUiStore();

const loading = ref(true);
const saving = ref(false);
const testing = ref(false);
const fetching = ref(false);
const errorMsg = ref<string | null>(null);
const loadError = ref<string | null>(null);
const testResult = ref<ImapTestResponse | null>(null);
// The step-up dialog for a test against a server other than the saved one
// (see useTestStepUp). `onTest` is a hoisted function declaration below.
const { stepUpOpen, stepUpError, onStepUpConfirm, confirmField, onTestAnswered, handledTestError } =
  useTestStepUp(onTest);
// And for a SAVE that would take the stored SMTP password ("use my outgoing
// email login") to another server or over a weaker connection: the same
// question, asked of the admin's own password, then the save is sent again.
const {
  stepUpOpen: saveStepUpOpen,
  stepUpError: saveStepUpError,
  onStepUpConfirm: onSaveStepUpConfirm,
  confirmField: saveConfirmField,
  onTestAnswered: onSaveAnswered,
  handledTestError: handledSaveError,
} = useTestStepUp(onSave);
const isPasswordSet = ref(false);
const lastPollAt = ref<string | null>(null);
const passwordTouched = ref(false);
const passwordField = ref<HTMLInputElement | null>(null);

const form = ref({
  enabled: false,
  use_smtp_credentials: true,
  host: '',
  port: 993,
  user: '',
  password: '',
  tls_mode: 'implicit' as 'implicit' | 'starttls' | 'none',
  mailbox: 'INBOX',
  post_fetch_action: 'mark_read' as 'mark_read' | 'untouched' | 'move' | 'delete',
  move_folder: 'fileHeron/Processed',
  notify_mode: 'off' as 'off' | 'human' | 'all',
  require_known_sender: true,
  tls_insecure: false,
});

function hydrate(s: ImapSettingsResponse) {
  form.value = {
    enabled: s.enabled,
    use_smtp_credentials: s.use_smtp_credentials,
    host: s.host,
    port: s.port,
    user: s.user,
    password: '',
    tls_mode: s.tls_mode,
    mailbox: s.mailbox,
    post_fetch_action: s.post_fetch_action,
    move_folder: s.move_folder,
    notify_mode: s.notify_mode,
    require_known_sender: s.require_known_sender,
    tls_insecure: s.tls_insecure,
  };
  isPasswordSet.value = s.is_password_set;
  lastPollAt.value = s.last_poll_at;
  passwordTouched.value = false;
}

async function load() {
  loading.value = true;
  loadError.value = null;
  try {
    const { data } = await getImapSettings();
    hydrate(data);
  } catch (err) {
    loadError.value = describe(err);
  } finally {
    loading.value = false;
  }
}

async function onSave() {
  saving.value = true;
  errorMsg.value = null;
  try {
    const { data } = await updateImapSettings({
      ...form.value,
      password: passwordTouched.value ? form.value.password : null,
      ...saveConfirmField(),
    });
    onSaveAnswered(true);
    hydrate(data);
    ui.pushToast(t('admin_imap.saved_toast'), 'success');
  } catch (err) {
    if (handledSaveError(err)) return;
    errorMsg.value = describe(err);
    // 422 MAIL_PASSWORD_REQUIRED: the inbox's own stored password would go to
    // another server, or over a weaker connection, without being typed again
    // (B4-01) - take the admin to the field.
    if (asEnvelope(err)?.code === 'MAIL_PASSWORD_REQUIRED') void nextTick(() => passwordField.value?.focus());
  } finally {
    saving.value = false;
  }
}

async function onTest() {
  testing.value = true;
  testResult.value = null;
  try {
    // The EDITED form, not the stored settings - see the route's note.
    const { data } = await testImap({
      host: form.value.host,
      port: form.value.port,
      user: form.value.use_smtp_credentials ? '' : form.value.user,
      password: form.value.use_smtp_credentials ? null : form.value.password || null,
      tls_mode: form.value.tls_mode,
      mailbox: form.value.mailbox,
      tls_insecure: form.value.tls_insecure,
      ...confirmField(),
    });
    testResult.value = data;
    onTestAnswered(data.ok);
  } catch (err) {
    if (handledTestError(err)) return;
    errorMsg.value = describe(err);
  } finally {
    testing.value = false;
  }
}

async function onFetchNow() {
  fetching.value = true;
  try {
    const { data } = await fetchInboxNow();
    if (data.ok && data.skipped) {
      ui.pushToast(t('admin_imap.fetch_skipped', { reason: data.skipped }), 'warn');
    } else if (data.ok && (data.ingested ?? 0) > 0) {
      ui.pushToast(t('admin_imap.fetch_done', { n: data.ingested ?? 0 }, data.ingested ?? 0), 'success');
    } else if (data.ok) {
      ui.pushToast(
        t('admin_imap.fetch_empty', { mailbox: data.mailbox ?? 'INBOX', total: data.total ?? 0 }),
        'success',
      );
    } else {
      ui.pushToast(data.error || t('admin_imap.fetch_failed'), 'warn');
    }
  } catch (err) {
    ui.pushToast(describe(err), 'warn');
  } finally {
    fetching.value = false;
  }
}

const actionOptions = ['mark_read', 'untouched', 'move', 'delete'] as const;
const notifyOptions = ['off', 'human', 'all'] as const;

onMounted(load);
</script>

<template>
  <div class="policy-page" data-density="operator">
    <AdminPageHeader />
    <p class="fh-field-help intro">{{ t('admin_imap.intro') }}</p>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="loadError" class="fh-notice" role="alert" data-tone="error">{{ loadError }}</div>

    <form v-else class="policy-form" @submit.prevent="onSave">
      <label class="toggle-row">
        <input v-model="form.enabled" type="checkbox" />
        <span>
          <span class="mode-name">{{ t('admin_imap.enable_label') }}</span>
          <span class="mode-help">{{ t('admin_imap.enable_help') }}</span>
        </span>
      </label>

      <div v-if="errorMsg" class="fh-notice" role="alert" data-tone="danger">{{ errorMsg }}</div>

      <h2 class="form-h2">{{ t('admin_imap.connection') }}</h2>

      <label class="toggle-row">
        <input v-model="form.use_smtp_credentials" type="checkbox" />
        <span>
          <span class="mode-name">{{ t('admin_imap.use_smtp') }}</span>
          <span class="mode-help">{{ t('admin_imap.use_smtp_help') }}</span>
        </span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('admin_imap.host') }}</span>
        <input v-model.trim="form.host" type="text" class="fh-field-input" autocomplete="off" />
      </label>
      <div class="row-2">
        <label class="fh-field">
          <span class="fh-field-label">{{ t('admin_imap.port') }}</span>
          <input v-model.number="form.port" type="number" class="fh-field-input" min="1" max="65535" />
        </label>
        <label class="fh-field">
          <span class="fh-field-label">{{ t('admin_imap.tls') }}</span>
          <select v-model="form.tls_mode" class="fh-field-input">
            <option value="implicit">{{ t('admin_imap.tls_implicit') }}</option>
            <option value="starttls">{{ t('admin_imap.tls_starttls') }}</option>
            <option value="none">{{ t('admin_imap.tls_none') }}</option>
          </select>
        </label>
      </div>
      <p v-if="form.use_smtp_credentials" class="fh-field-help using-login">
        {{ t('admin_imap.using_login', { user: form.user || t('admin_imap.using_login_unset') }) }}
      </p>
      <template v-else>
        <label class="fh-field">
          <span class="fh-field-label">{{ t('admin_imap.user') }}</span>
          <input v-model.trim="form.user" type="text" class="fh-field-input" autocomplete="off" />
        </label>
        <label class="fh-field">
          <span class="fh-field-label">{{ t('admin_imap.password') }}</span>
          <input
            ref="passwordField"
            v-model="form.password"
            type="password"
            class="fh-field-input"
            autocomplete="new-password"
            :placeholder="isPasswordSet ? '••••••••' : ''"
            @input="passwordTouched = true"
          />
          <span class="fh-field-help">
            {{ isPasswordSet ? t('admin_imap.password_set_help') : t('admin_imap.password_help') }}
          </span>
        </label>
      </template>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('admin_imap.mailbox') }}</span>
        <input v-model.trim="form.mailbox" type="text" class="fh-field-input" />
      </label>

      <h2 class="form-h2">{{ t('admin_imap.behaviour') }}</h2>
      <p class="fh-field-help">
        {{ t('admin_imap.schedule_moved') }}
        <RouterLink :to="{ name: 'admin-scheduled-tasks' }">{{ t('admin.nav.scheduled_tasks') }}</RouterLink>
      </p>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('admin_imap.post_fetch') }}</span>
        <select v-model="form.post_fetch_action" class="fh-field-input">
          <option v-for="a in actionOptions" :key="a" :value="a">
            {{ t(`admin_imap.action_${a}`) }}
          </option>
        </select>
        <span class="fh-field-help">{{ t(`admin_imap.action_${form.post_fetch_action}_help`) }}</span>
      </label>
      <label v-if="form.post_fetch_action === 'move'" class="fh-field">
        <span class="fh-field-label">{{ t('admin_imap.move_folder') }}</span>
        <input v-model.trim="form.move_folder" type="text" class="fh-field-input" />
      </label>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('admin_imap.notify') }}</span>
        <select v-model="form.notify_mode" class="fh-field-input">
          <option v-for="n in notifyOptions" :key="n" :value="n">
            {{ t(`admin_imap.notify_${n}`) }}
          </option>
        </select>
      </label>
      <label class="fh-field check-row">
        <input v-model="form.tls_insecure" type="checkbox" />
        <span>
          <span class="fh-field-label">{{ t('admin_imap.tls_insecure') }}</span>
          <span class="fh-field-help">{{ t('admin_imap.tls_insecure_help') }}</span>
        </span>
      </label>
      <label class="fh-field check-row">
        <input v-model="form.require_known_sender" type="checkbox" />
        <span>
          <span class="fh-field-label">{{ t('admin_imap.require_known_sender') }}</span>
          <span class="fh-field-help">{{ t('admin_imap.require_known_sender_help') }}</span>
        </span>
      </label>

      <div class="actions">
        <button type="submit" class="fh-btn" :disabled="saving">{{ t('common.save') }}</button>
        <button type="button" class="fh-btn-text" :disabled="testing" @click="onTest">
          {{ t('admin_imap.test') }}
        </button>
        <button type="button" class="fh-btn-text" :disabled="fetching" @click="onFetchNow">
          {{ t('admin_imap.fetch_now') }}
        </button>
      </div>

      <div v-if="testResult" class="fh-notice" :data-tone="testResult.ok ? 'success' : 'danger'">
        <strong>{{ testResult.ok ? t('admin_imap.test_ok') : t('admin_imap.test_fail') }}</strong>
        <template v-if="testResult.ok">
          <span> - {{ t('admin_imap.folders') }}: {{ testResult.folders.join(', ') }}</span>
        </template>
        <template v-else>
          <div class="fh-mono">{{ testResult.error }}</div>
          <div v-if="testResult.hint">{{ testResult.hint }}</div>
        </template>
      </div>
    </form>

    <!-- Outside the settings form: each dialog is a form of its own, and its
         submit bubbled into the settings form, which saved the page. -->
    <!-- Opened once the server has refused: testing a server other than the
         saved one, using the saved password, is the one case that can send that
         password somewhere it has never been sent. -->
    <StepUpDialog
      :open="stepUpOpen"
      :title="t('admin_imap.step_up_title')"
      :message="t('admin_imap.step_up_help')"
      :confirm-label="t('admin_imap.test')"
      :busy="testing"
      :error="stepUpError"
      @confirm="onStepUpConfirm"
      @cancel="stepUpOpen = false"
    />
    <StepUpDialog
      :open="saveStepUpOpen"
      :title="t('admin_imap.step_up_title')"
      :message="t('errors.STEP_UP_REQUIRED')"
      :confirm-label="t('common.save')"
      :busy="saving"
      :error="saveStepUpError"
      @confirm="onSaveStepUpConfirm"
      @cancel="saveStepUpOpen = false"
    />
  </div>
</template>

<style scoped>
.intro {
  margin: var(--fh-space-2) 0 var(--fh-space-4);
}
.row-2 {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--fh-space-3);
}
.toggle-row {
  display: flex;
  gap: var(--fh-space-2);
  align-items: flex-start;
  margin-bottom: var(--fh-space-4);
}
.mode-name {
  display: block;
  font-weight: 500;
}
.mode-help {
  display: block;
  color: var(--fh-ink-soft);
  font-size: var(--fh-text-body-sm);
}
.actions {
  display: flex;
  gap: var(--fh-space-3);
  align-items: center;
  margin: var(--fh-space-4) 0;
}
</style>
