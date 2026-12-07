<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { getEmailChangePolicy, updateEmailChangePolicy } from '@/api/admin';
import { useSettingsSection } from '@/composables/useSettingsSection';
import { useAuthStore } from '@/stores/auth';
import type { EmailChangeOidcMode, EmailChangeVerificationMode } from '@/types/api';

const { t } = useI18n();
const auth = useAuthStore();

const verificationMode = ref<EmailChangeVerificationMode>('verify_new');
const selfService = ref(false);
const oidcMode = ref<EmailChangeOidcMode>('reset_setpw');

const VERIFICATION_MODES: EmailChangeVerificationMode[] = ['verify_new', 'verify_both', 'immediate'];
const OIDC_MODES: EmailChangeOidcMode[] = ['reset_setpw', 'reset_only', 'keep'];

const { loading, saving, errorMsg, loadError, onSave } = useSettingsSection({
  load: getEmailChangePolicy,
  save: () =>
    updateEmailChangePolicy({
      verification_mode: verificationMode.value,
      self_service: selfService.value,
      oidc_mode: oidcMode.value,
    }),
  apply: (data) => {
    verificationMode.value = data.verification_mode;
    selfService.value = data.self_service;
    oidcMode.value = data.oidc_mode;
  },
  // The self-service flag drives `can_change_own_email` on /me, which the
  // Account page reads to show/hide its email-change block.
  afterSave: () => auth.refreshMe(),
  savedToastKey: 'admin_settings_email_change.saved_toast',
});
</script>

<template>
  <div class="policy-page" data-density="operator">
    <!-- A tab of the Sign-in page: the header is AdminTabShell's. -->
    <p class="fh-field-help intro">{{ t('admin_settings_email_change.intro') }}</p>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="loadError" class="fh-notice" role="alert" data-tone="error">{{ loadError }}</div>

    <form v-else class="policy-form" @submit.prevent="onSave">
      <!-- Verification mode -->
      <fieldset class="opt-fieldset">
        <legend class="fh-field-label">
          {{ t('admin_settings_email_change.mode_label') }}
        </legend>
        <label v-for="m in VERIFICATION_MODES" :key="m" class="opt-radio">
          <input v-model="verificationMode" type="radio" :value="m" />
          <span class="opt-text">
            <span class="opt-name">{{ t(`admin_settings_email_change.mode.${m}`) }}</span>
            <span class="fh-field-help">{{ t(`admin_settings_email_change.mode_help.${m}`) }}</span>
          </span>
        </label>
      </fieldset>

      <!-- SSO-bound behaviour -->
      <fieldset class="opt-fieldset">
        <legend class="fh-field-label">
          {{ t('admin_settings_email_change.oidc_label') }}
        </legend>
        <label v-for="m in OIDC_MODES" :key="m" class="opt-radio">
          <input v-model="oidcMode" type="radio" :value="m" />
          <span class="opt-text">
            <span class="opt-name">{{ t(`admin_settings_email_change.oidc.${m}`) }}</span>
            <span class="fh-field-help">{{ t(`admin_settings_email_change.oidc_help.${m}`) }}</span>
          </span>
        </label>
      </fieldset>

      <!-- Self-service toggle -->
      <fieldset class="toggle-fieldset">
        <label class="toggle">
          <input v-model="selfService" type="checkbox" />
          <span>{{ t('admin_settings_email_change.self_service_label') }}</span>
        </label>
        <p class="fh-field-help">{{ t('admin_settings_email_change.self_service_help') }}</p>
      </fieldset>

      <div v-if="errorMsg" class="fh-notice" role="alert" data-tone="error">{{ errorMsg }}</div>

      <div class="actions">
        <button type="submit" class="fh-btn" :disabled="saving">
          {{ saving ? t('common.loading') : t('common.save') }}
        </button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.policy-page {
  max-width: none;
}

.intro {
  margin: var(--fh-space-2) 0 var(--fh-space-3);
  max-width: 64ch;
}

.loading {
  color: var(--fh-subtle);
  padding: var(--fh-space-4) 0;
}

.policy-form {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-4);
  margin-top: var(--fh-space-3);
}

.opt-fieldset,
.toggle-fieldset {
  border: 1px solid var(--fh-rule);
  border-radius: var(--fh-radius-sm);
  padding: var(--fh-space-3);
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
}

.opt-radio {
  display: flex;
  align-items: flex-start;
  gap: var(--fh-space-2);
  cursor: pointer;
}

.opt-radio input {
  margin-top: 4px;
}

.opt-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.opt-name {
  color: var(--fh-ink);
}

.toggle {
  display: inline-flex;
  align-items: center;
  gap: var(--fh-space-2);
  cursor: pointer;
}

.actions {
  display: flex;
  gap: var(--fh-space-3);
}
</style>
