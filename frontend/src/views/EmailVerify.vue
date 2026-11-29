<script setup lang="ts">
  import AuthCanvas from '@/components/AuthCanvas.vue'
  import { verifyEmail } from '@/api/auth'
  import { useMailedLinkAction } from '@/composables/useMailedLinkAction'

  const { state, error, act } = useMailedLinkAction((token) => verifyEmail({ token }))
</script>

<template>
  <AuthCanvas>
    <span class="fh-eyebrow fh-rise" data-stagger="1">/ {{ $t('verify.eyebrow') }}</span>

    <template v-if="state === 'ready'">
      <h1 class="fh-display fh-rise" data-stagger="2">{{ $t('verify.ready_title') }}</h1>
      <p class="fh-rise" data-stagger="2">{{ $t('verify.ready_subtitle') }}</p>
      <button
        type="button"
        class="fh-btn fh-rise"
        data-stagger="3"
        data-testid="mailed-link-act"
        style="margin-top: 1rem"
        @click="act"
      >
        {{ $t('verify.act') }}
      </button>
    </template>

    <template v-else-if="state === 'working'">
      <h1 class="fh-display fh-rise" data-stagger="2">{{ $t('verify.verifying') }}</h1>
    </template>

    <template v-else-if="state === 'done'">
      <h1 class="fh-display fh-rise" data-stagger="2">{{ $t('verify.ok_title') }}</h1>
      <p class="fh-rise" data-stagger="2">{{ $t('verify.ok_subtitle') }}</p>
      <RouterLink to="/login" class="fh-btn fh-rise" data-stagger="3" style="margin-top: 1rem">
        {{ $t('verify.to_login') }} <span aria-hidden="true">→</span>
      </RouterLink>
    </template>

    <template v-else>
      <h1 class="fh-display fh-rise" data-stagger="2">{{ $t('verify.error_title') }}</h1>
      <div class="fh-notice fh-rise" data-stagger="2" data-tone="error" role="alert">
        {{ error }}
      </div>
      <RouterLink to="/login" class="fh-btn-text fh-rise" data-stagger="3">
        ← {{ $t('common.back') }}
      </RouterLink>
    </template>
  </AuthCanvas>
</template>
