<template>
  <div class="fh-prose manage-notifications">
    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>

    <div v-else-if="errorCode" class="error-state">
      <span class="fh-eyebrow">{{ t('manage_notifications.eyebrow') }}</span>
      <h1 class="fh-display-md">{{ t('manage_notifications.invalid_title') }}</h1>
      <p class="fh-field-help">
        {{
          t(`manage_notifications.errors.${errorCode}`, t('manage_notifications.errors.generic'))
        }}
      </p>
    </div>

    <template v-else>
      <span class="fh-eyebrow fh-rise" data-stagger="1">{{
        t('manage_notifications.eyebrow')
      }}</span>
      <h1 class="fh-display fh-rise" data-stagger="2">{{ t('manage_notifications.title') }}</h1>
      <p class="fh-field-help fh-rise intro" data-stagger="2">
        {{
          displayName
            ? t('manage_notifications.intro_named', { name: displayName })
            : t('manage_notifications.intro')
        }}
      </p>

      <div
        v-if="askedCategory"
        class="confirm-banner fh-rise"
        data-stagger="3"
        data-testid="unsubscribe-ask"
      >
        <span>{{ t('manage_notifications.ask_unsubscribe', { category: askedLabel }) }}</span>
        <button
          type="button"
          class="fh-btn"
          data-testid="mailed-link-act"
          :disabled="saving"
          @click="unsubscribeAsked"
        >
          {{ t('manage_notifications.unsubscribe') }}
        </button>
      </div>

      <div v-else-if="confirmedCategory" class="confirm-banner fh-rise" data-stagger="3">
        <span>{{ t('manage_notifications.unsubscribed', { category: confirmedLabel }) }}</span>
        <button type="button" class="fh-btn-text" :disabled="saving" @click="undo">
          {{ t('manage_notifications.undo') }}
        </button>
      </div>

      <hr class="fh-rule" />

      <NotificationPreferencesTable
        :items="items"
        :saving="saving"
        :highlight="askedCategory ?? confirmedCategory"
        @change="onChange"
      />

      <p v-if="savedAt" class="fh-field-help saved">{{ t('common.saved') }}</p>
      <p v-if="saveError" class="fh-notice" data-tone="error" role="alert">
        {{ t('manage_notifications.save_failed') }}
      </p>
    </template>
  </div>
</template>

<script setup lang="ts">
  import { computed, onMounted, ref } from 'vue'
  import { useI18n } from 'vue-i18n'
  import { useRoute } from 'vue-router'

  import {
    fetchSubscriptions,
    unsubscribeCategory,
    updateSubscriptions,
  } from '@/api/notificationSubscriptions'
  import NotificationPreferencesTable from '@/components/NotificationPreferencesTable.vue'
  import type { NotificationChannel, PreferenceItem } from '@/types/api'
  import { asEnvelope } from '@/api/client'
  import { useSavedFlash } from '@/composables/useSavedFlash'
  import { preferenceKey } from '@/utils/notificationPrefs'

  const route = useRoute()
  const { t, te } = useI18n()

  const token = computed(() => String(route.params.token))

  const items = ref<PreferenceItem[]>([])
  const displayName = ref('')
  const loading = ref(true)
  const saving = ref(false)
  const errorCode = ref<string | null>(null)
  const { savedAt, flashSaved } = useSavedFlash()
  const saveError = ref(false)

  // The category an `?off=` link names, until its button is pressed.
  const askedCategory = ref<string | null>(null)
  const confirmedCategory = ref<string | null>(null)
  const previousChannel = ref<NotificationChannel | null>(null)

  function labelOf(category: string | null): string {
    if (!category) return ''
    const key = `notif_bell.cat.${category}`
    return te(key) ? t(key) : category
  }
  const askedLabel = computed(() => labelOf(askedCategory.value))
  const confirmedLabel = computed(() => labelOf(confirmedCategory.value))

  function codeOf(err: unknown): string {
    return asEnvelope(err)?.code ?? 'generic'
  }

  async function load() {
    loading.value = true
    errorCode.value = null
    try {
      const { data } = await fetchSubscriptions(token.value)
      items.value = data.items
      displayName.value = data.display_name
    } catch (err) {
      errorCode.value = codeOf(err)
      return
    } finally {
      loading.value = false
    }

    // ?off=<category>: OFFER the unsubscribe; its button applies it. Never
    // applied on load - a mail link scanner renders this page too
    // (composables/useMailedLinkAction.ts).
    // `one_click` is checked as well as `locked`: the operational alerts stay
    // changeable on this page but must not be switched off by following a link
    // from an email. Emails sent before that rule existed still carry an `?off=`
    // for them, so this lands on the preferences view with no offer - the
    // server refuses it either way.
    const off = route.query.off
    if (typeof off === 'string' && off) {
      const row = items.value.find((i) => i.category === off)
      // `!== false`, not a truthiness check: an absent flag means an older
      // backend (rolling update, or a cached bundle), and treating that as
      // "not allowed" would silently break the ?off= link for EVERY category.
      // Absent -> permitted, matching the field's server-side default; the
      // server refuses the operational ones regardless, and it is authoritative.
      if (row && !row.locked && row.one_click !== false && row.channel !== 'off') {
        askedCategory.value = off
      }
    }
  }

  async function unsubscribeAsked() {
    const category = askedCategory.value
    if (!category) return
    saving.value = true
    saveError.value = false
    askedCategory.value = null
    try {
      const { data } = await unsubscribeCategory(token.value, category)
      items.value = data.items
      confirmedCategory.value = data.category
      previousChannel.value = data.previous_channel
    } catch {
      // Pressed, and it did not happen: say so and offer it again.
      askedCategory.value = category
      saveError.value = true
    } finally {
      saving.value = false
    }
  }

  async function onChange(key: string, channel: NotificationChannel) {
    saving.value = true
    saveError.value = false
    // The BROWSER has already moved the dropdown by the time this runs, so a
    // refused save must put the row back and say so - the same defect the
    // signed-in preferences table fixed (fe-correct-5), missed in this sibling:
    // here it was an unhandled rejection and a select showing a preference the
    // server does not have, on a page with no toast host to fall back on.
    const row = items.value.find((i) => preferenceKey(i) === key)
    const previous = row?.channel
    try {
      const { data } = await updateSubscriptions(token.value, { [key]: channel })
      items.value = data.items
      flashSaved()
    } catch {
      if (row && previous !== undefined) row.channel = previous
      saveError.value = true
    } finally {
      saving.value = false
    }
  }

  async function undo() {
    if (!confirmedCategory.value || !previousChannel.value) return
    const cat = confirmedCategory.value
    const chan = previousChannel.value
    confirmedCategory.value = null
    previousChannel.value = null
    await onChange(cat, chan)
  }

  onMounted(load)
</script>

<style scoped>
  .manage-notifications {
    max-width: 640px;
  }

  .loading {
    color: var(--fh-subtle);
    padding: var(--fh-space-3) 0;
  }

  .intro {
    max-width: 60ch;
  }

  .confirm-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--fh-space-3);
    background: var(--fh-accent-soft);
    border: var(--fh-border);
    border-left: 2px solid var(--fh-accent);
    border-radius: var(--fh-radius-sm);
    padding: var(--fh-space-2) var(--fh-space-3);
    margin-top: var(--fh-space-3);
  }

  .saved {
    color: var(--fh-success);
    margin-top: var(--fh-space-2);
  }
</style>
