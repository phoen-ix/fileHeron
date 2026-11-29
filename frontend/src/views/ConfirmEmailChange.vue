<script setup lang="ts">
  import { computed } from 'vue'

  import AuthCanvas from '@/components/AuthCanvas.vue'
  import { confirmEmailChange } from '@/api/auth'
  import { useMailedLinkAction } from '@/composables/useMailedLinkAction'

  const { state, error, result, act } = useMailedLinkAction(
    async (token) => (await confirmEmailChange({ token })).data,
  )

  // Both addresses must confirm in `verify_both` mode: until the other one
  // has, this click is recorded and the change is not applied yet.
  const applied = computed(() => result.value?.applied === true)
  const setPasswordRequired = computed(() => result.value?.set_password_required === true)
</script>

<template>
  <AuthCanvas>
    <span class="fh-eyebrow fh-rise" data-stagger="1"
      >/ {{ $t('confirm_email_change.eyebrow') }}</span
    >

    <template v-if="state === 'ready'">
      <h1 class="fh-display fh-rise" data-stagger="2">
        {{ $t('confirm_email_change.ready_title') }}
      </h1>
      <p class="fh-rise" data-stagger="2">{{ $t('confirm_email_change.ready_subtitle') }}</p>
      <button
        type="button"
        class="fh-btn fh-rise"
        data-stagger="3"
        data-testid="mailed-link-act"
        style="margin-top: 1rem"
        @click="act"
      >
        {{ $t('confirm_email_change.act') }}
      </button>
    </template>

    <template v-else-if="state === 'working'">
      <h1 class="fh-display fh-rise" data-stagger="2">
        {{ $t('confirm_email_change.confirming') }}
      </h1>
    </template>

    <template v-else-if="state === 'done' && applied">
      <h1 class="fh-display fh-rise" data-stagger="2">{{ $t('confirm_email_change.ok_title') }}</h1>
      <p class="fh-rise" data-stagger="2">{{ $t('confirm_email_change.ok_subtitle') }}</p>
      <p v-if="setPasswordRequired" class="fh-notice fh-rise" data-stagger="2" data-tone="info">
        {{ $t('confirm_email_change.set_password_note') }}
      </p>
      <RouterLink to="/login" class="fh-btn fh-rise" data-stagger="3" style="margin-top: 1rem">
        {{ $t('confirm_email_change.to_login') }} <span aria-hidden="true">→</span>
      </RouterLink>
    </template>

    <template v-else-if="state === 'done'">
      <h1 class="fh-display fh-rise" data-stagger="2">
        {{ $t('confirm_email_change.pending_title') }}
      </h1>
      <p class="fh-rise" data-stagger="2">{{ $t('confirm_email_change.pending_subtitle') }}</p>
    </template>

    <template v-else>
      <h1 class="fh-display fh-rise" data-stagger="2">
        {{ $t('confirm_email_change.error_title') }}
      </h1>
      <div class="fh-notice fh-rise" data-stagger="2" data-tone="error" role="alert">
        {{ error }}
      </div>
      <RouterLink to="/login" class="fh-btn-text fh-rise" data-stagger="3">
        ← {{ $t('common.back') }}
      </RouterLink>
    </template>
  </AuthCanvas>
</template>
