<script setup lang="ts">
/* "powered by file:Heron" at the foot of the pages outsiders see: the public
 * link page and the two public secret pages. The company's own name stands at
 * the top of those pages; this is the product's one line, a link an admin can
 * switch off (Branding). Not shown while the instance still carries the
 * product's name - the top line says it already. */
import { computed } from 'vue';
import { useI18n } from 'vue-i18n';

import { PROJECT_NAME, PROJECT_URL } from '@/config/project';
import { useSiteStore } from '@/stores/site';

const { t } = useI18n();
const site = useSiteStore();
const isOwnName = computed(
  () => site.appName.replace(':', '').toLowerCase() === PROJECT_NAME.replace(':', '').toLowerCase(),
);
const show = computed(() => (site.branding.powered_by ?? true) && !isOwnName.value);
</script>

<template>
  <p v-if="show" class="powered-by fh-mono" data-testid="powered-by">
    <a :href="PROJECT_URL" target="_blank" rel="noopener noreferrer">{{
      t('public_share.powered_by', { name: PROJECT_NAME })
    }}</a>
  </p>
</template>

<style scoped>
.powered-by {
  margin-top: var(--fh-space-6);
  font-size: var(--fh-text-mono-sm);
  color: var(--fh-subtle);
}

.powered-by a {
  color: inherit;
  text-decoration: none;
}

.powered-by a:hover {
  color: var(--fh-accent);
}
</style>
