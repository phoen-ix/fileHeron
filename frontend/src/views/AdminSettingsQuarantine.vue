<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { getAvStatus, getQuarantineSettings, reloadAvSignatures, updateQuarantineSettings } from '@/api/admin';
import SettingsSectionForm from '@/components/admin/SettingsSectionForm.vue';
import { useApiError } from '@/composables/useApiError';
import { useSettingsSection } from '@/composables/useSettingsSection';
import { useUiStore } from '@/stores/ui';
import type { AvStatusResponse } from '@/types/api';
import { formatInSiteTime } from '@/utils/datetime';

const { t, locale } = useI18n();
const { describe } = useApiError();
const ui = useUiStore();

const notifyAdmins = ref(false);

const { loading, saving, errorMsg, loadError, onSave } = useSettingsSection({
  load: getQuarantineSettings,
  save: () => updateQuarantineSettings({ notify_admins: notifyAdmins.value }),
  apply: (data) => {
    notifyAdmins.value = data.notify_admins;
  },
  savedToastKey: 'admin_settings_quarantine.saved_toast',
});

// v1.1.6 - AV engine status
const avStatus = ref<AvStatusResponse | null>(null);
const avLoading = ref(true);
const avReloading = ref(false);

async function loadAvStatus() {
  avLoading.value = true;
  try {
    const { data } = await getAvStatus();
    avStatus.value = data;
  } catch (err) {
    // Render the failure inline rather than toasting - the section
    // header still wants to be visible even if the status fetch failed.
    avStatus.value = {
      available: false,
      av_skip: false,
      version: null,
      sigs_version: null,
      sigs_date: null,
      raw: null,
      error: describe(err),
      last_reload_at: null,
    };
  } finally {
    avLoading.value = false;
  }
}

async function onReloadAv() {
  avReloading.value = true;
  try {
    await reloadAvSignatures();
    ui.pushToast(t('admin_av.reload_done'), 'success');
    await loadAvStatus();
  } catch (err) {
    ui.pushToast(describe(err), 'error');
  } finally {
    avReloading.value = false;
  }
}

function fmtLastReload(iso: string | null): string {
  if (!iso) return t('admin_av.never_reloaded');
  return formatInSiteTime(iso, locale.value, { second: '2-digit' });
}

onMounted(() => void loadAvStatus());
</script>

<template>
  <div class="policy-page" data-density="operator">
    <SettingsSectionForm
      :intro="t('admin_settings_quarantine.intro')"
      :loading="loading"
      :saving="saving"
      :error-msg="errorMsg"
      :load-error="loadError"
      @save="onSave"
    >
      <label class="toggle-row">
        <input v-model="notifyAdmins" type="checkbox" />
        <span>
          <span class="toggle-name">{{ t('admin_settings_quarantine.toggle_label') }}</span>
          <span class="toggle-help">{{ t('admin_settings_quarantine.toggle_help') }}</span>
        </span>
      </label>
    </SettingsSectionForm>

    <hr class="fh-rule av-divider" />

    <section class="av-section">
      <h2 class="av-h2">{{ t('admin_av.title') }}</h2>
      <p class="fh-field-help intro">{{ t('admin_av.intro') }}</p>

      <div v-if="avLoading" class="loading">{{ t('common.loading') }}</div>

      <template v-else-if="avStatus">
        <div v-if="avStatus.av_skip" class="fh-notice" data-tone="info">
          {{ t('admin_av.av_skip_notice') }}
        </div>
        <div v-else-if="!avStatus.available" class="fh-notice" role="alert" data-tone="error">
          {{ t('admin_av.unavailable_notice', { error: avStatus.error ?? '-' }) }}
        </div>

        <dl class="av-kv">
          <dt>{{ t('admin_av.daemon_label') }}</dt>
          <dd class="fh-mono">{{ avStatus.version ?? '-' }}</dd>

          <dt>{{ t('admin_av.sigs_version_label') }}</dt>
          <dd class="fh-mono">{{ avStatus.sigs_version ?? '-' }}</dd>

          <dt>{{ t('admin_av.sigs_date_label') }}</dt>
          <dd class="fh-mono">{{ avStatus.sigs_date ?? '-' }}</dd>

          <dt>{{ t('admin_av.last_reload_label') }}</dt>
          <dd class="fh-mono">{{ fmtLastReload(avStatus.last_reload_at) }}</dd>
        </dl>

        <div class="actions">
          <button type="button" class="fh-btn" :disabled="avReloading || !avStatus.available" @click="onReloadAv">
            {{ avReloading ? t('common.loading') : t('admin_av.reload_button') }}
          </button>
        </div>
        <p class="fh-field-help">{{ t('admin_av.reload_help') }}</p>
      </template>
    </section>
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

.actions {
  display: flex;
  gap: var(--fh-space-3);
}

.av-divider {
  margin: var(--fh-space-6) 0 var(--fh-space-4);
}

.av-section {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-3);
}

.av-h2 {
  font-family: var(--fh-font-display);
  font-size: 1.5rem;
  font-weight: 400;
  letter-spacing: -0.01em;
  margin: 0;
  color: var(--fh-ink);
}

.av-kv {
  display: grid;
  grid-template-columns: max-content 1fr;
  column-gap: var(--fh-space-4);
  row-gap: var(--fh-space-2);
  margin: 0;
}

.av-kv dt {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}

.av-kv dd {
  margin: 0;
}
</style>
