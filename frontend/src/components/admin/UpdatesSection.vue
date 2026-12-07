<script setup lang="ts">
import { ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { getUpdatesSettings, updateUpdatesSettings } from '@/api/admin';
import { useSettingsSection } from '@/composables/useSettingsSection';
import SettingsSectionForm from '@/components/admin/SettingsSectionForm.vue';

// The server switches automatic updates off when this URL changes (B7-03):
// `saved` says whether it changed, so the page re-reads them only then.
const emit = defineEmits<{ saved: [urlChanged: boolean] }>();

const { t } = useI18n();

const apiUrl = ref('');
let savedUrl = '';
let urlChanged = false;
const { loading, saving, errorMsg, loadError, onSave } = useSettingsSection({
  load: getUpdatesSettings,
  save: () => {
    const next = apiUrl.value.trim();
    urlChanged = next !== savedUrl;
    return updateUpdatesSettings({ api_url: next });
  },
  apply: (data) => {
    apiUrl.value = data.api_url;
    savedUrl = data.api_url;
  },
  afterSave: () => {
    emit('saved', urlChanged);
  },
  savedToastKey: 'admin_updates.saved_toast',
});
</script>

<template>
  <SettingsSectionForm
    :intro="t('admin_updates.intro')"
    :loading="loading"
    :saving="saving"
    :error-msg="errorMsg"
    :load-error="loadError"
    :can-save="!!apiUrl"
    @save="onSave"
  >
    <label class="fh-field">
      <span class="fh-field-label">{{ t('admin_updates.url_label') }}</span>
      <input
        v-model.trim="apiUrl"
        class="fh-field-input fh-field-mono"
        type="url"
        required
        :placeholder="t('admin_updates.url_placeholder')"
      />
      <span class="fh-field-help">{{ t('admin_updates.url_help') }}</span>
    </label>

    <p class="fh-field-help">
      {{ t('admin_updates.schedule_moved') }}
      <RouterLink :to="{ name: 'admin-scheduled-tasks' }">{{ t('admin.nav.scheduled_tasks') }}</RouterLink>
    </p>
  </SettingsSectionForm>
</template>
