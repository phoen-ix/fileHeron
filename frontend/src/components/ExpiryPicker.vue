<template>
  <div class="expiry-picker">
    <!-- A label with no control labels nothing; name the button group. -->
    <span :id="labelId" class="fh-field-label">{{ label ?? t('expiry.label') }}</span>
    <div class="presets" role="group" :aria-labelledby="labelId">
      <button
        v-for="preset in presets"
        :key="preset.id"
        type="button"
        class="preset-btn"
        :class="{ active: activePreset === preset.id }"
        :aria-pressed="activePreset === preset.id"
        :disabled="disabled"
        @click="applyPreset(preset)"
      >
        {{ t(`expiry.presets.${preset.id}`) }}
      </button>
    </div>
    <input
      ref="inputEl"
      v-model="inputValue"
      :aria-label="t('expiry.custom_placeholder')"
      type="datetime-local"
      class="fh-field-input custom-picker"
      :placeholder="t('expiry.custom_placeholder')"
      :min="minAttr"
      :disabled="disabled || activePreset === 'never'"
      @blur="restoreDisplayedValue"
    />
    <div class="hint">
      <span class="fh-mono">{{ hintText }}</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue';
import { useI18n } from 'vue-i18n';

import { siteLocalIsoToEpochMs, siteNowPlusIso } from '@/utils/datetime';

// The form holds more than one of these (a share's expiry, a secret's).
const labelId = useId();

const props = defineProps<{
  /** string = local ISO datetime; null = "Never" picked; undefined =
   *  parent hasn't initialized (picker fills with default 7d on mount). */
  modelValue: string | null | undefined;
  disabled?: boolean;
  /** Optional override of the preset buttons (default = the share set).
   *  e.g. API tokens pass ['7d','30d','90d','1y','never']. */
  presets?: readonly PresetId[];
  /** A preset counts from when the files are READY, not from now (the new-
   *  share form). The active preset's duration is emitted as `relative`
   *  (seconds); a typed date, or "never", emits null - those stay exact. */
  fromReady?: boolean;
  /** Replaces the default "Expires" label (a secret request is "Open until"). */
  label?: string;
}>();

const emit = defineEmits<{
  'update:modelValue': [value: string | null];
  'update:relative': [seconds: number | null];
}>();

const { t } = useI18n();

const DAY = 24 * 60 * 60 * 1000;
type PresetId = '1h' | '1d' | '7d' | '14d' | '30d' | '60d' | '90d' | '1y' | 'never';
const PRESET_MS: Record<PresetId, number | null> = {
  '1h': 60 * 60 * 1000,
  '1d': DAY,
  '7d': 7 * DAY,
  '14d': 14 * DAY,
  '30d': 30 * DAY,
  '60d': 60 * DAY,
  '90d': 90 * DAY,
  '1y': 365 * DAY,
  never: null,
};
interface Preset {
  id: PresetId;
  ms: number | null; // null = "never"; the sentinel emits null to the parent
}
const DEFAULT_PRESET_IDS: PresetId[] = ['1h', '1d', '7d', '14d', '30d', 'never'];
const presets: Preset[] = (props.presets ?? DEFAULT_PRESET_IDS).map((id) => ({
  id,
  ms: PRESET_MS[id],
}));

// dt = null means "never expires" (v1.1.4). Anything else is a
// "YYYY-MM-DDTHH:mm:ss" wall-clock string in the admin-set SITE timezone -
// the same zone the app *displays* expiry in (formatInSiteTime). Anchoring
// the picker to the site tz (via siteNowPlusIso) instead of the browser tz
// means a "7 days" pick lands exactly 7 days out and shows the time the user
// picked, even when the viewer's browser tz differs from the site tz.
// ShareCreate converts this string back to UTC with siteLocalIsoToUtcIso.
//
// An unset value opens on the longest timed preset up to 7 days. It was always
// 7 days, so a secret form whose admin maximum is 3 days opened on a date past
// its own buttons and already blocked.
const seedPreset: (Preset & { ms: number }) | undefined = presets
  .filter((p): p is Preset & { ms: number } => p.ms !== null && p.ms <= 7 * DAY)
  .sort((a, b) => b.ms - a.ms)
  .at(0);
const dt = ref<string | null>(
  props.modelValue === undefined ? siteNowPlusIso(seedPreset?.ms ?? 7 * DAY) : props.modelValue,
);
/** Which preset button the initial value corresponds to, if any. This was a
 *  hard-coded '7d' for every non-null value, so a picker seeded with the token
 *  forms' 90-day default highlighted "7 days" next to a date three months out. */
function presetFor(value: string | null | undefined): PresetId | null {
  if (value === null) return 'never';
  if (value === undefined) return seedPreset?.id ?? null; // the default seeded into `dt` above
  const ahead = siteLocalIsoToEpochMs(value) - Date.now();
  const hit = presets.find((p) => p.ms !== null && Math.abs(ahead - p.ms) <= 60_000);
  return hit?.id ?? null;
}
const activePreset = ref<PresetId | null>(presetFor(props.modelValue));

watch(dt, (v) => {
  emit('update:modelValue', v);
});

watch(
  () => props.modelValue,
  (v) => {
    if (v === undefined) return;
    if (v !== dt.value) dt.value = v;
  },
);

// Emit the initial default upward so the parent has a fully-known value
// without needing to mirror our preset table.
if (props.modelValue === undefined) emit('update:modelValue', dt.value);

function applyPreset(preset: Preset) {
  if (preset.ms === null) {
    dt.value = null;
    activePreset.value = 'never';
    return;
  }
  dt.value = siteNowPlusIso(preset.ms);
  activePreset.value = preset.id;
}

// Bridge the native <input type="datetime-local"> (minute precision,
// "YYYY-MM-DDTHH:mm") to the component's site-tz wall-clock contract
// ("YYYY-MM-DDTHH:mm:ss"). Null = "never".
const inputValue = computed<string>({
  get: () => (dt.value ? dt.value.slice(0, 16) : ''),
  set: (v: string) => {
    // An empty value is NOT "never". A native datetime-local reports '' while a
    // segment is cleared or half-typed (Backspace in Chrome, the clear button in
    // Firefox/Safari), and mapping that to null silently turned a 90-day API
    // token into a permanent one while the "90 days" preset stayed highlighted.
    // Never is chosen with its own preset; an incomplete field keeps the last
    // valid value.
    if (v) dt.value = `${v}:00`;
  },
});

const inputEl = ref<HTMLInputElement | null>(null);
/** The ignored '' above leaves the DOM showing an empty field while the model
 *  keeps its value; put the real value back when the user leaves the field. */
function restoreDisplayedValue() {
  if (inputEl.value && inputEl.value.value !== inputValue.value) {
    inputEl.value.value = inputValue.value;
  }
}

// Prevent picking a past instant - the site-tz "now" at page load, to the
// minute. Evaluated once (no reactive deps); a coarse floor is sufficient.
const minAttr = siteNowPlusIso(0).slice(0, 16);

const expiresInMs = computed(() => {
  if (!dt.value) return 0;
  // dt is a site-tz wall-clock string; resolve it to an instant in the site
  // tz before differencing against now.
  return siteLocalIsoToEpochMs(dt.value) - Date.now();
});

/** The active timed preset's duration, when presets count from ready. */
const relativeSeconds = computed<number | null>(() => {
  if (!props.fromReady) return null;
  const preset = presets.find((p) => p.id === activePreset.value);
  return preset && preset.ms !== null ? preset.ms / 1000 : null;
});
watch(
  relativeSeconds,
  (v) => {
    emit('update:relative', v);
  },
  { immediate: true },
);

const hintText = computed(() => {
  if (activePreset.value === 'never' || dt.value === null) {
    return t('expiry.never_help');
  }
  if (relativeSeconds.value !== null && activePreset.value) {
    return t('expiry.after_ready', { duration: t(`expiry.presets.${activePreset.value}`) });
  }
  const ms = expiresInMs.value;
  if (ms <= 0) return t('expiry.in_past');
  // The third argument is the plural COUNT. vue-i18n selects the form from it,
  // not from the interpolation payload - so `t(key, { n })` alone always
  // rendered the plural branch and every one-day expiry read "in 1 days" /
  // "in 1 Tagen" (audit 2026-07-30, fe-i18n-a11y-12).
  const minutes = Math.round(ms / 60_000);
  if (minutes < 60) return t('expiry.in_minutes', { n: minutes }, minutes);
  const hours = Math.round(minutes / 60);
  if (hours < 24) return t('expiry.in_hours', { n: hours }, hours);
  const days = Math.round(hours / 24);
  return t('expiry.in_days', { n: days }, days);
});

// Manual edits on the picker invalidate the active preset highlight.
// Skipped when dt is null (Never state - no comparison possible).
watch(dt, (newV) => {
  if (newV === null) return;
  if (!activePreset.value || activePreset.value === 'never') return;
  const preset = presets.find((p) => p.id === activePreset.value);
  if (!preset || preset.ms === null) return;
  const expected = siteNowPlusIso(preset.ms);
  // Both are site-tz wall-clock strings; compare as instants in the site tz.
  // Allow a 60-second tolerance band - the time elapsed during click.
  if (Math.abs(siteLocalIsoToEpochMs(newV) - siteLocalIsoToEpochMs(expected)) > 60_000) {
    activePreset.value = null;
  }
});
</script>

<style scoped>
.expiry-picker {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-2);
  margin-bottom: var(--fh-space-3);
}

.presets {
  display: flex;
  gap: var(--fh-space-1);
  flex-wrap: wrap;
}

.preset-btn {
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  text-transform: uppercase;
  letter-spacing: 0.06em;
  padding: var(--fh-space-1) var(--fh-space-3);
  background: transparent;
  color: var(--fh-subtle);
  border: var(--fh-border);
  border-radius: var(--fh-radius-sm);
  cursor: pointer;
  transition:
    border-color var(--fh-duration-fast) var(--fh-easing),
    color var(--fh-duration-fast) var(--fh-easing),
    background var(--fh-duration-fast) var(--fh-easing);
}

.preset-btn:hover:not(:disabled) {
  border-color: var(--fh-ink-soft);
  color: var(--fh-ink);
}

.preset-btn.active {
  background: var(--fh-ink);
  border-color: var(--fh-ink);
  color: var(--fh-paper);
}

.preset-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.custom-picker {
  width: 100%;
}

.hint {
  color: var(--fh-subtle);
  font-size: var(--fh-text-body-sm);
}
</style>
