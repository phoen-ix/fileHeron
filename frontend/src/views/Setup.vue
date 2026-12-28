<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { SUPPORTED_LOCALES } from '@/i18n';
import { useRoute, useRouter } from 'vue-router';

import AuthCanvas from '@/components/AuthCanvas.vue';
import { completeSetup, getSetupStatus, SETUP_FEATURES, type SetupFeature } from '@/api/setup';
import { useApiError } from '@/composables/useApiError';
import { useAuthStore } from '@/stores/auth';

const { t, locale } = useI18n();
const route = useRoute();
const router = useRouter();
const { describe } = useApiError();
const auth = useAuthStore();

const email = ref('');
const displayName = ref('');
const password = ref('');
const passwordConfirm = ref('');
const submitting = ref(false);
const errorMsg = ref<string | null>(null);

// What a fresh install lacked from its first minute: its own name (every mail
// to the company's clients was signed "fileHeron"), the company's time zone
// (every time was shown in UTC) and a word about the optional features, which
// ship switched off. All optional; an empty name keeps the product's.
const companyName = ref('');
// The storage limit a new client account starts with (GB; 0 = none). Every
// account used to start unlimited, so one client could fill the disk.
const clientQuotaGb = ref<number | ''>(5);
function browserTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  } catch {
    return '';
  }
}
const timeZone = ref(browserTimeZone());
const timeZones: readonly string[] =
  typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : [];
const features = ref<SetupFeature[]>([]);

// install.sh prints /setup?token=...; the backend refuses the wizard without it
// when SETUP_TOKEN is configured. Taken from the URL once and then dropped from
// the address bar, so it does not linger in history. The field only appears
// when the server wants a token the URL did not bring.
const setupToken = ref(typeof route.query.token === 'string' ? route.query.token : '');
const tokenFromUrl = setupToken.value !== '';
const tokenRequired = ref(false);

onMounted(async () => {
  if (tokenFromUrl) void router.replace({ query: {} });
  try {
    const { data } = await getSetupStatus();
    tokenRequired.value = data.token_required;
  } catch {
    /* the submit reports any refusal */
  }
});

async function onSubmit() {
  errorMsg.value = null;
  if (password.value !== passwordConfirm.value) {
    errorMsg.value = t('setup.error.password_mismatch');
    return;
  }
  if (password.value.length < 12) {
    errorMsg.value = t('setup.error.password_too_short');
    return;
  }
  submitting.value = true;
  try {
    await completeSetup({
      email: email.value.trim(),
      password: password.value,
      display_name: displayName.value.trim(),
      setup_token: setupToken.value.trim() || null,
      locale: SUPPORTED_LOCALES.find((code) => code === locale.value) ?? 'en',
      company_name: companyName.value.trim() || null,
      timezone: timeZone.value.trim() || null,
      client_quota_gb: clientQuotaGb.value === '' ? null : clientQuotaGb.value,
      features: features.value,
    });
    // Auto-login the new admin so they go straight into the app.
    await auth.login(email.value.trim(), password.value);
    // Flip the cached flag so the router stops redirecting here.
    auth.setupRequired = false;
    // To the admin Overview, which says what is still to do on a fresh install
    // (mail, backup). It was the start page: a name, a role and two links.
    await router.push({ name: 'admin-overview' });
  } catch (err) {
    errorMsg.value = describe(err);
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <AuthCanvas>
    <h1 class="fh-display-lg setup-title">{{ t('setup.title') }}</h1>
    <p class="fh-field-help setup-intro">{{ t('setup.intro') }}</p>

    <form class="setup-form" @submit.prevent="onSubmit">
      <h2 class="setup-h2">{{ t('setup.account_heading') }}</h2>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('common.email') }}</span>
        <input v-model.trim="email" type="email" class="fh-field-input" autocomplete="username" required autofocus />
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('common.display_name') }}</span>
        <input v-model.trim="displayName" type="text" class="fh-field-input" maxlength="120" required />
        <span class="fh-field-help">{{ t('setup.display_name_help') }}</span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('common.password') }}</span>
        <input
          v-model="password"
          type="password"
          class="fh-field-input"
          autocomplete="new-password"
          required
          minlength="12"
        />
        <span class="fh-field-help">{{ t('setup.password_help') }}</span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('setup.password_confirm') }}</span>
        <input v-model="passwordConfirm" type="password" class="fh-field-input" autocomplete="new-password" required />
      </label>

      <label v-if="tokenRequired && !tokenFromUrl" class="fh-field">
        <span class="fh-field-label">{{ t('setup.token_label') }}</span>
        <input
          v-model="setupToken"
          type="text"
          class="fh-field-input fh-mono"
          autocomplete="off"
          spellcheck="false"
          required
        />
        <span class="fh-field-help">{{ t('setup.token_help') }}</span>
      </label>

      <h2 class="setup-h2">{{ t('setup.company_heading') }}</h2>
      <label class="fh-field">
        <span class="fh-field-label">{{ t('setup.company_name') }}</span>
        <input
          v-model.trim="companyName"
          type="text"
          class="fh-field-input"
          maxlength="120"
          autocomplete="organization"
          data-testid="setup-company"
        />
        <span class="fh-field-help">{{ t('setup.company_name_help') }}</span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('setup.timezone') }}</span>
        <input
          v-model.trim="timeZone"
          type="text"
          class="fh-field-input"
          list="setup-timezones"
          maxlength="64"
          autocomplete="off"
          spellcheck="false"
          data-testid="setup-timezone"
        />
        <datalist id="setup-timezones">
          <option v-for="zone in timeZones" :key="zone" :value="zone"></option>
        </datalist>
        <span class="fh-field-help">{{ t('setup.timezone_help') }}</span>
      </label>

      <label class="fh-field">
        <span class="fh-field-label">{{ t('setup.client_quota') }}</span>
        <input
          v-model.number="clientQuotaGb"
          type="number"
          class="fh-field-input fh-field-mono"
          min="0"
          max="1000000"
          step="1"
          data-testid="setup-client-quota"
        />
        <span class="fh-field-help">{{ t('setup.client_quota_help') }}</span>
      </label>

      <h2 class="setup-h2">{{ t('setup.features_heading') }}</h2>
      <p class="fh-field-help setup-features-intro">{{ t('setup.features_intro') }}</p>
      <label v-for="feature in SETUP_FEATURES" :key="feature" class="setup-feature">
        <input v-model="features" type="checkbox" :value="feature" :data-testid="`setup-feature-${feature}`" />
        <span>
          <span class="setup-feature-label">{{ t(`setup.feature.${feature}.label`) }}</span>
          <span class="setup-feature-help">{{ t(`setup.feature.${feature}.help`) }}</span>
        </span>
      </label>

      <div v-if="errorMsg" class="fh-notice" role="alert" data-tone="error">{{ errorMsg }}</div>

      <button type="submit" class="fh-btn" :disabled="submitting || !email || !password">
        {{ submitting ? t('common.loading') : t('setup.submit') }}
      </button>
    </form>
  </AuthCanvas>
</template>

<style scoped>
.setup-title {
  margin: 0 0 var(--fh-space-2);
}
.setup-intro {
  margin: 0 0 var(--fh-space-4);
  max-width: 48ch;
}
.setup-form {
  display: flex;
  flex-direction: column;
  gap: var(--fh-space-3);
  max-width: 28rem;
}
.setup-h2 {
  margin: var(--fh-space-4) 0 0;
  font-size: var(--fh-text-body-md);
  font-weight: 600;
}
.setup-h2:first-child {
  margin-top: 0;
}
.setup-features-intro {
  margin: 0;
}
/* One click target per feature: the box, its name and its explanation. */
.setup-feature {
  display: flex;
  gap: var(--fh-space-3);
  align-items: flex-start;
  cursor: pointer;
}
.setup-feature input {
  margin-top: 0.3em;
  flex: none;
}
.setup-feature-label {
  display: block;
  font-weight: 500;
}
.setup-feature-help {
  display: block;
  font-size: var(--fh-text-body-sm);
  color: var(--fh-ink-soft);
}
</style>
