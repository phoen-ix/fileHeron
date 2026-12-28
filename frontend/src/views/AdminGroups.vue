<script setup lang="ts">
/* /admin/groups - list + create groups (admin only). */
import { computed, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';

import { createGroup, listGroups } from '@/api/groups';
import AdminPageHeader from '@/components/admin/AdminPageHeader.vue';
import Pager from '@/components/Pager.vue';
import { useApiError } from '@/composables/useApiError';
import { usePaginatedList } from '@/composables/usePaginatedList';
import { useSiteDateFormat } from '@/composables/useSiteDateFormat';
import { useUiStore } from '@/stores/ui';
import type { GroupResponse } from '@/types/api';

const router = useRouter();
const ui = useUiStore();
const { t } = useI18n();
const { formatDateOnly: formatDate } = useSiteDateFormat();
const { describe } = useApiError();

const showForm = ref(false);
const newName = ref('');
const newDescription = ref('');
const newSeeUploads = ref(false);
const creating = ref(false);
const formError = ref<string | null>(null);

// One request for every group (it answers in well under a second at 500),
// and the shared skeleton owns loading/error state.
const { items, loading, errorMsg, load } = usePaginatedList<GroupResponse>(() =>
  listGroups().then((r) => ({ items: r.data.items })),
);

// Search and pages, on the list already in hand: all 504 groups of a
// mid-sized install stood in one table with no way to find one (promotion
// analysis F-020).
const PAGE_SIZE = 50;
const q = ref('');
const page = ref(1);
const matching = computed(() => {
  const needle = q.value.trim().toLocaleLowerCase();
  if (!needle) return items.value;
  return items.value.filter(
    (g) => g.name.toLocaleLowerCase().includes(needle) || (g.description ?? '').toLocaleLowerCase().includes(needle),
  );
});
const shown = computed(() => matching.value.slice((page.value - 1) * PAGE_SIZE, page.value * PAGE_SIZE));
watch(q, () => {
  page.value = 1;
});

/** Close the form EMPTY - after a create and on Cancel alike, so reopening
 *  never shows the last attempt's values under its error. */
function closeForm() {
  showForm.value = false;
  newName.value = '';
  newDescription.value = '';
  newSeeUploads.value = false;
  formError.value = null;
}

async function onCreate() {
  formError.value = null;
  creating.value = true;
  try {
    await createGroup({
      name: newName.value.trim(),
      description: newDescription.value.trim() || null,
      members_see_uploads: newSeeUploads.value,
    });
    closeForm();
    ui.pushToast(t('admin_groups.created_toast'), 'success');
    await load();
  } catch (err) {
    formError.value = describe(err);
  } finally {
    creating.value = false;
  }
}

function open(g: GroupResponse) {
  router.push({ name: 'admin-group-detail', params: { id: g.id } });
}

onMounted(load);
</script>

<template>
  <div class="fh-page" data-density="operator">
    <AdminPageHeader>
      <template #actions>
        <button v-if="!showForm" type="button" class="fh-btn" @click="showForm = true">
          {{ t('admin_groups.new_group') }} <span aria-hidden="true">→</span>
        </button>
      </template>
    </AdminPageHeader>

    <hr class="fh-rule" />

    <form v-if="showForm" class="create-form" @submit.prevent="onCreate">
      <h2 class="form-h2">{{ t('admin_groups.create_heading') }}</h2>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('admin_groups.name_label') }}</span>
        <input
          v-model.trim="newName"
          class="fh-field-input"
          type="text"
          maxlength="120"
          required
          :placeholder="t('admin_groups.name_placeholder')"
        />
      </label>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('admin_groups.description_label') }}</span>
        <textarea v-model.trim="newDescription" class="fh-field-input message-input" rows="2" maxlength="4000" />
      </label>
      <label class="checkbox">
        <input v-model="newSeeUploads" type="checkbox" data-testid="group-see-uploads" />
        <span>
          <span class="cb-label">{{ t('admin_groups.see_uploads_label') }}</span>
          <span class="cb-help">{{ t('admin_groups.see_uploads_help') }}</span>
        </span>
      </label>
      <div v-if="formError" class="fh-notice" role="alert" data-tone="error">{{ formError }}</div>
      <div class="form-actions">
        <button type="submit" class="fh-btn" :disabled="creating || !newName">
          {{ creating ? t('common.loading') : t('admin_groups.create_submit') }}
        </button>
        <button type="button" class="fh-btn-text" @click="closeForm">
          {{ t('common.cancel') }}
        </button>
      </div>
    </form>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="errorMsg" class="fh-notice" role="alert" data-tone="error">{{ errorMsg }}</div>

    <template v-else-if="items.length > 0">
      <div class="list-tools">
        <input
          v-model="q"
          :aria-label="t('admin_groups.search_placeholder')"
          type="search"
          class="fh-field-input search"
          autocomplete="off"
          :placeholder="t('admin_groups.search_placeholder')"
        />
        <span class="fh-mono count" data-testid="group-count">{{
          t('admin_groups.count', { shown: matching.length, total: items.length })
        }}</span>
      </div>
      <p v-if="matching.length === 0" class="fh-field-help">{{ t('admin_groups.no_match') }}</p>
      <div v-else class="fh-table-scroll">
        <table class="group-table">
          <thead>
            <tr>
              <th>{{ t('admin_groups.col.name') }}</th>
              <th>{{ t('admin_groups.col.kind') }}</th>
              <th>{{ t('admin_groups.col.members') }}</th>
              <th>{{ t('admin_groups.col.created') }}</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="g in shown" :key="g.id" tabindex="0" @click="open(g)" @keydown.enter="open(g)">
              <td>
                <div class="row-name">{{ g.name }}</div>
                <div v-if="g.description" class="row-desc">{{ g.description }}</div>
              </td>
              <td>
                <span v-if="g.members_see_uploads" class="fh-pill" data-state="warn">
                  {{ t('admin_groups.see_uploads_flag') }}
                </span>
                <span v-else class="fh-mono row-plain">{{ t('admin_groups.kind_normal') }}</span>
              </td>
              <td class="numeric fh-mono">{{ g.member_count }}</td>
              <td class="fh-mono">{{ formatDate(g.created_at) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <Pager v-model:page="page" :total="matching.length" :page-size="PAGE_SIZE" />
    </template>

    <div v-else class="empty-state">
      <p class="fh-display-md">{{ t('admin_groups.empty_title') }}</p>
      <p class="fh-field-help">{{ t('admin_groups.empty_subtitle') }}</p>
    </div>
  </div>
</template>

<style scoped>
.create-form {
  background: var(--fh-paper-raised);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  padding: var(--fh-space-4);
  margin-bottom: var(--fh-space-5);
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
}

.form-h2 {
  font-family: var(--fh-font-display);
  font-size: 1.25rem;
  margin: 0 0 var(--fh-space-2);
}

.message-input {
  resize: vertical;
  font-family: inherit;
  line-height: 1.5;
}

.checkbox {
  display: flex;
  gap: var(--fh-space-2);
  align-items: flex-start;
  padding: var(--fh-space-2) 0;
}

.cb-label {
  display: block;
  color: var(--fh-ink);
}

.cb-help {
  display: block;
  font-size: var(--fh-text-body-sm);
  color: var(--fh-subtle);
}

.form-actions {
  display: flex;
  gap: var(--fh-space-3);
  align-items: center;
}

.list-tools {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--fh-space-3);
  margin-bottom: var(--fh-space-3);
}

.search {
  flex: 1 1 16rem;
  max-width: 28rem;
  min-width: 0;
}

.count {
  color: var(--fh-subtle);
  font-size: var(--fh-text-mono-sm);
}

.loading {
  color: var(--fh-subtle);
  padding: var(--fh-space-5) 0;
}

.group-table {
  width: 100%;
  border-collapse: collapse;
}

.group-table th {
  text-align: left;
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--fh-subtle);
  font-weight: 500;
  padding: var(--fh-space-2) var(--fh-space-3) var(--fh-space-2) 0;
  border-bottom: var(--fh-border);
}

.group-table th.numeric,
.group-table td.numeric {
  text-align: right;
}

.group-table tbody tr {
  cursor: pointer;
  transition: background var(--fh-duration-fast) var(--fh-easing);
}

.group-table tbody tr:hover {
  background: var(--fh-paper-raised);
}

.group-table tbody tr:focus-visible {
  outline: 2px solid var(--fh-focus-ring);
  outline-offset: -2px;
}

.group-table td {
  padding: var(--fh-space-3) var(--fh-space-3) var(--fh-space-3) 0;
  border-bottom: var(--fh-border);
  vertical-align: middle;
}

.row-name {
  color: var(--fh-ink);
}

.row-desc {
  font-size: var(--fh-text-body-sm);
  color: var(--fh-subtle);
  margin-top: 2px;
}

.row-plain {
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-subtle);
}

.empty-state {
  padding: var(--fh-space-6) 0;
  text-align: center;
}
</style>
