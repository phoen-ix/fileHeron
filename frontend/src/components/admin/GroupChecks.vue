<!-- Which groups a rule applies to. With a handful of groups this is a list of
     checkboxes. With many it printed every group so that a few could be
     ticked - 500 names before or between the page's actual settings (promotion
     analysis F-020) - so past FEW it shows only the groups that are chosen,
     each with Remove, and a search field that offers matching groups to add.
     The two-factor, public-link, API-token, share-approval and secrets policy
     pages and the invitation form each carried their own copy of the list. -->
<script setup lang="ts" generic="G extends { id: number; name: string }">
import { computed, ref } from 'vue';
import { useI18n } from 'vue-i18n';

/** Up to this many groups are all shown, as checkboxes. */
const FEW = 12;
/** How many matches the search offers at a time. */
const OFFERED = 8;

const props = defineProps<{
  groups: G[];
  selectedIds: number[];
  disabled?: boolean;
}>();
const emit = defineEmits<{ toggle: [group: G] }>();
const { t } = useI18n();

const query = ref('');
const many = computed(() => props.groups.length > FEW);
const chosen = computed(() => props.groups.filter((g) => props.selectedIds.includes(g.id)));
const matches = computed(() => {
  const needle = query.value.trim().toLocaleLowerCase();
  if (!needle) return [];
  return props.groups.filter((g) => !props.selectedIds.includes(g.id) && g.name.toLocaleLowerCase().includes(needle));
});
const offered = computed(() => matches.value.slice(0, OFFERED));

function add(g: G) {
  emit('toggle', g);
  query.value = '';
}
</script>

<template>
  <ul v-if="!many" class="group-checks">
    <li v-for="g in groups" :key="g.id">
      <label class="group-check">
        <input type="checkbox" :checked="selectedIds.includes(g.id)" :disabled="disabled" @change="emit('toggle', g)" />
        <span class="group-name">{{ g.name }}</span>
      </label>
    </li>
  </ul>
  <div v-else class="group-pick" data-testid="group-pick">
    <ul v-if="chosen.length > 0" class="picked-list">
      <li v-for="g in chosen" :key="g.id" class="picked-row">
        <span class="group-name">{{ g.name }}</span>
        <button type="button" class="fh-btn-text danger" :disabled="disabled" @click="emit('toggle', g)">
          {{ t('common.remove') }}
        </button>
      </li>
    </ul>
    <p v-else class="fh-field-help none-chosen">{{ t('group_pick.none_chosen') }}</p>
    <input
      v-model.trim="query"
      :aria-label="t('group_pick.search', { n: groups.length })"
      type="search"
      class="fh-field-input"
      autocomplete="off"
      :disabled="disabled"
      :placeholder="t('group_pick.search', { n: groups.length })"
    />
    <ul v-if="offered.length > 0" class="group-suggestions">
      <li v-for="g in offered" :key="g.id">
        <button type="button" class="group-suggest" @click="add(g)">
          <span class="group-name">{{ g.name }}</span>
        </button>
      </li>
    </ul>
    <p v-if="matches.length > offered.length" class="fh-field-help">
      {{ t('group_pick.more', { n: matches.length - offered.length }) }}
    </p>
    <p v-else-if="query && matches.length === 0" class="fh-field-help">{{ t('group_pick.no_match') }}</p>
  </div>
</template>

<style scoped>
.group-checks,
.picked-list,
.group-suggestions {
  list-style: none;
  margin: var(--fh-space-1) 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-1);
}

.group-check {
  display: inline-flex;
  align-items: center;
  gap: var(--fh-space-2);
  cursor: pointer;
}

.group-name {
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
}

.group-pick {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
}

.picked-row {
  display: flex;
  align-items: baseline;
  gap: var(--fh-space-3);
}

.none-chosen {
  margin: 0;
}

.group-suggestions {
  border: 1px solid var(--fh-rule);
  border-radius: var(--fh-radius-sm);
  padding: var(--fh-space-1);
}

.group-suggest {
  width: 100%;
  text-align: left;
  background: none;
  border: none;
  padding: var(--fh-space-1) var(--fh-space-2);
  cursor: pointer;
}

.group-suggest:hover,
.group-suggest:focus-visible {
  background: var(--fh-paper-sunk);
}

.fh-btn-text.danger {
  color: var(--fh-danger);
}
</style>
