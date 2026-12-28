<script setup lang="ts">
import { useI18n } from 'vue-i18n';

import { LANGUAGES, setLocale, type SupportedLocale } from '@/i18n';

const { locale, t } = useI18n();

function pick(l: SupportedLocale) {
  setLocale(l);
}
</script>

<template>
  <div class="lang" role="group" :aria-label="t('a11y.language_switcher')">
    <!-- One button per language of the app (`LANGUAGES`); which form of
         address a visitor reads is the instance's choice. -->
    <template v-for="(lang, i) in LANGUAGES" :key="lang.code">
      <span v-if="i > 0" aria-hidden="true">·</span>
      <button
        type="button"
        class="lang-btn"
        :class="{ active: locale === lang.code }"
        :aria-pressed="locale === lang.code"
        :aria-label="lang.name"
        @click="pick(lang.code)"
      >
        {{ lang.short }}
      </button>
    </template>
  </div>
</template>

<style scoped>
.lang {
  display: inline-flex;
  gap: var(--fh-space-1);
  align-items: center;
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  letter-spacing: 0.08em;
  color: var(--fh-subtle);
}

.lang-btn {
  background: none;
  border: none;
  font: inherit;
  color: inherit;
  padding: 2px 4px;
  cursor: pointer;
  border-bottom: 1px solid transparent;
  transition: color var(--fh-duration-fast) var(--fh-easing);
}

.lang-btn:hover {
  color: var(--fh-ink);
}

.lang-btn.active {
  color: var(--fh-ink);
  border-bottom-color: var(--fh-accent);
}
</style>
