<template>
  <!-- eslint-disable-next-line vuejs-accessibility/no-static-element-interactions -- the <li> carries tabindex=0 + @keydown.enter; the rule cannot see it; revisited with the modal focus work -->
  <li class="notif-row" tabindex="0" @keydown.enter="emit('click')" @click="emit('click')">
    <span class="notif-eyebrow fh-mono">{{ t(`notif_bell.cat.${item.category}`) }}</span>
    <span class="notif-headline">{{ headline }}</span>
    <span class="notif-time fh-mono">{{ relTime }}</span>
  </li>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';

import type { NotificationItem as NItem } from '@/types/api';
import { formatInSiteTime, parseServerDate } from '@/utils/datetime';
import { monthStyle } from '@/i18n';

const props = defineProps<{ item: NItem }>();
const emit = defineEmits<{ click: [] }>();
const { t, te, locale } = useI18n();

const SUB_TEMPLATE_FIELD: Partial<Record<string, string>> = {
  ops_alert: 'reason',
  secret_viewed: 'via',
  secret_ended: 'reason',
  secret_request_update: 'outcome',
  // A discard of files added to a live share (outcome=added_files_discarded)
  // rides the share_rejected category; a share-level rejection has no outcome.
  share_rejected: 'outcome',
};

const headline = computed(() => {
  // Each category has its own template under notif_bell.headline.{category}
  // with the payload spread. Use $t with arguments - fall back to the
  // generic line if the key is missing entirely.
  // A task is named by what it does (`job_title`); a row written before that
  // existed, or about a task with no name, falls back to its code name.
  const raw: Record<string, unknown> = props.item.payload || {};
  const payload: Record<string, unknown> = { job_title: raw.job_name, ...raw };
  // A few categories carry a field that picks the sub-template: ops_alert's
  // `reason` (cron_failed / update_triggered / rollback_triggered...), and a
  // secret's `via` (who viewed it) and `reason` (how it ended).
  const subField = SUB_TEMPLATE_FIELD[props.item.category];
  if (subField) {
    const sub = payload[subField] as string | undefined;
    const key = `notif_bell.headline.${props.item.category}.${sub ?? 'generic'}`;
    if (te(key)) return t(key, payload);
    return t(`notif_bell.headline.${props.item.category}.generic`, payload);
  }
  const key = `notif_bell.headline.${props.item.category}`;
  // A payload that carries a file count picks the singular/plural form.
  const count = payload.file_count;
  if (te(key)) {
    return typeof count === 'number' ? t(key, payload, count) : t(key, payload);
  }
  return t('notif_bell.headline.generic');
});

const relTime = computed(() => {
  const created = parseServerDate(props.item.created_at).getTime();
  const diff = Date.now() - created;
  const min = Math.round(diff / 60_000);
  if (min < 1) return t('notif_bell.just_now');
  if (min < 60) return t('notif_bell.min_ago', { n: min });
  const hr = Math.round(min / 60);
  if (hr < 24) return t('notif_bell.hr_ago', { n: hr });
  return formatInSiteTime(props.item.created_at, locale.value, {
    year: undefined,
    month: monthStyle(locale.value),
    day: 'numeric',
    hour: undefined,
    minute: undefined,
  });
});
</script>

<style scoped>
.notif-row {
  display: grid;
  grid-template-columns: 1fr auto;
  gap: 4px 12px;
  align-items: baseline;
  padding: var(--fh-space-3);
  border-bottom: var(--fh-border);
  cursor: pointer;
  transition: background var(--fh-duration-fast) var(--fh-easing);
}

.notif-row:hover {
  background: var(--fh-paper-sunk);
}

.notif-eyebrow {
  grid-column: 1;
  font-size: 10px;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--fh-subtle);
}

.notif-headline {
  grid-column: 1 / -1;
  color: var(--fh-ink);
  font-size: var(--fh-text-body-md);
  line-height: 1.4;
}

.notif-time {
  grid-column: 2;
  grid-row: 1;
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-subtle);
  white-space: nowrap;
}
</style>
