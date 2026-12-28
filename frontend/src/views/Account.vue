<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { useI18n } from 'vue-i18n';

import { setAccessToken } from '@/api/client';
import * as accountApi from '@/api/account';
import * as twoFaApi from '@/api/twoFactor';
import SectionQuickNav, { type QuickNavSection } from '@/components/SectionQuickNav.vue';
import ApiTokenPanel from '@/components/ApiTokenPanel.vue';
import NotificationPreferences from '@/components/NotificationPreferences.vue';
import OIDCConnectPanel from '@/components/OIDCConnectPanel.vue';
import PasswordStrength from '@/components/PasswordStrength.vue';
import SessionRow from '@/components/SessionRow.vue';
import WebAuthnPanel from '@/components/WebAuthnPanel.vue';
import { useApiError } from '@/composables/useApiError';
import { ALLOWED_LANDING_ROUTES, LANDING_LABEL_KEYS } from '@/composables/useEffectiveLanding';
import { useScrollSpy } from '@/composables/useScrollSpy';
import { useSiteDateFormat } from '@/composables/useSiteDateFormat';
import { LANGUAGE_CHOICES, formality, setLocale, setPersonalFormality, type LanguageChoice } from '@/i18n';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import type { AdminNavCollapseMode, Locale, SessionRecord, TotpStatusResponse } from '@/types/api';

const auth = useAuthStore();
const ui = useUiStore();
const { describe } = useApiError();
const { t } = useI18n();

/* --- profile (display name + locale + landing page) -------------------- */
const displayName = ref('');
const locale = ref<Locale>('en');
const landingPage = ref<string | null>(null);
// "Home" is offered only while the home page is on.
const landingOptions = computed(() =>
  ALLOWED_LANDING_ROUTES.filter((name) => name !== 'home' || auth.user?.home_page_enabled),
);
const nameSaving = ref(false);
/* --- admin sidebar collapse mode (admins only) ------------------------- */
const navMode = ref<AdminNavCollapseMode>('accordion');

const nameDirty = computed(() => {
  const trimmed = displayName.value.trim();
  return trimmed !== '' && trimmed !== auth.user?.display_name;
});

async function saveDisplayName() {
  const trimmed = displayName.value.trim();
  if (!trimmed || trimmed === auth.user?.display_name) return;
  nameSaving.value = true;
  try {
    await accountApi.updateDisplayName(trimmed);
    await auth.refreshMe();
    displayName.value = auth.user?.display_name ?? trimmed;
    ui.pushToast(t('account.display_name_saved'), 'success');
  } catch (e) {
    ui.pushToast(t('account.display_name_save_failed') + ' ' + describe(e), 'error');
  } finally {
    nameSaving.value = false;
  }
}

/* --- email change (self-service, when enabled by the admin) ------------- */
const emailNew = ref('');
const emailPw = ref('');
const emailSubmitting = ref(false);
const emailError = ref<string | null>(null);
const { formatDate } = useSiteDateFormat();

// A change waiting for its confirmation link. Shown whether or not
// self-service is enabled: an admin can start a change for this user, and
// cancelling one's own pending change is always allowed.
const pendingEmail = ref<accountApi.PendingEmailChange | null>(null);
const pendingCancelling = ref(false);

async function loadPendingEmail() {
  try {
    pendingEmail.value = (await accountApi.getPendingEmailChange()).data.pending;
  } catch {
    pendingEmail.value = null;
  }
}

async function cancelPendingEmail() {
  const pending = pendingEmail.value;
  if (!pending) return;
  const ok = await ui.confirm({
    message: t('account.email_change_cancel_confirm', { email: pending.new_email }),
    danger: true,
  });
  if (!ok) return;
  pendingCancelling.value = true;
  try {
    await accountApi.cancelOwnEmailChange();
    pendingEmail.value = null;
    ui.pushToast(t('account.email_change_cancelled'), 'success');
  } catch (e) {
    ui.pushToast(describe(e), 'error');
  } finally {
    pendingCancelling.value = false;
  }
}

async function changeEmail() {
  emailError.value = null;
  const next = emailNew.value.trim();
  if (!next || next === auth.user?.email) {
    emailError.value = t('account.email_change_unchanged');
    return;
  }
  emailSubmitting.value = true;
  try {
    const { data } = await accountApi.requestEmailChange({
      new_email: next,
      current_password: emailPw.value,
    });
    emailNew.value = '';
    emailPw.value = '';
    ui.pushToast(data.applied ? t('account.email_change_applied') : t('account.email_change_pending'), 'success');
    if (data.applied) {
      pendingEmail.value = null;
      await auth.refreshMe();
    } else {
      await loadPendingEmail();
    }
  } catch (e) {
    emailError.value = describe(e);
  } finally {
    emailSubmitting.value = false;
  }
}

/* --- password change ---------------------------------------------------- */
const currentPw = ref('');
const newPw = ref('');
const pwSubmitting = ref(false);
const pwError = ref<string | null>(null);

/* --- 2FA + sessions ----------------------------------------------------- */
const totpStatus = ref<TotpStatusResponse | null>(null);
const sessions = ref<SessionRecord[]>([]);

onMounted(async () => {
  if (auth.user) {
    displayName.value = auth.user.display_name;
    locale.value = auth.user.locale;
    landingPage.value = auth.user.default_landing_page;
    navMode.value = auth.user.admin_nav_collapse_mode ?? 'accordion';
  }
  await Promise.all([loadTotp(), loadSessions(), loadPendingEmail()]);
});

async function changeNavMode(m: AdminNavCollapseMode) {
  if (navMode.value === m) return;
  const previous = navMode.value;
  navMode.value = m;
  try {
    await accountApi.updateAdminNavMode(m);
    await auth.refreshMe();
    ui.pushToast(t('account.admin_nav.saved_toast'), 'success');
  } catch (e) {
    navMode.value = previous;
    ui.pushToast(t('account.admin_nav.save_failed') + ' ' + describe(e), 'error');
  }
}

async function changeLandingPage(value: string | null) {
  if (value === landingPage.value) return;
  const previous = landingPage.value;
  landingPage.value = value;
  try {
    await accountApi.updateDefaultLandingPage(value);
    await auth.refreshMe();
    ui.pushToast(t('account.landing.saved_toast'), 'success');
  } catch (e) {
    landingPage.value = previous;
    ui.pushToast(t('account.landing.save_failed') + ' ' + describe(e), 'error');
  }
}

// A failed fetch used to leave `totpStatus` null, which the template renders
// as "Two-factor auth is off" plus a setup prompt - telling a user who HAS 2FA
// that they do not. Unknown is shown as unknown.
const totpLoadFailed = ref(false);

async function loadTotp() {
  totpLoadFailed.value = false;
  try {
    const r = await twoFaApi.getStatus();
    totpStatus.value = r.data;
  } catch {
    totpLoadFailed.value = true;
  }
}

async function loadSessions() {
  try {
    const r = await accountApi.listSessions();
    sessions.value = r.data.items;
  } catch {
    /* non-fatal */
  }
}

async function changePassword() {
  pwError.value = null;
  pwSubmitting.value = true;
  try {
    const res = await accountApi.changePassword({
      current_password: currentPw.value,
      new_password: newPw.value,
    });
    currentPw.value = '';
    newPw.value = '';
    ui.pushToast(t('account.password_changed_toast'), 'success');
    // `change_password` revokes EVERY refresh token, this device's included, so
    // the tab used to keep working on its unexpired access token and then get
    // bounced to /login up to 15 minutes later, mid-task. The route now mints a
    // fresh session for this device (every other device stays signed out, which
    // is the point) - adopt it (audit #2).
    if (res?.data?.access_token) setAccessToken(res.data.access_token);
    await auth.refreshMe();
  } catch (e) {
    pwError.value = describe(e);
  } finally {
    pwSubmitting.value = false;
  }
}

async function revokeSession(id: number) {
  try {
    await accountApi.revokeSession(id);
    sessions.value = sessions.value.filter((s) => s.id !== id);
    ui.pushToast(t('account.session_revoked_toast'), 'success');
  } catch (e) {
    ui.pushToast(describe(e), 'error');
  }
}

async function onRevokeOthers() {
  if (!(await ui.confirm({ message: t('account.session_revoke_others_confirm'), danger: true }))) return;
  try {
    await accountApi.revokeOtherSessions();
    await loadSessions();
    ui.pushToast(t('account.session_revoke_others_toast'), 'success');
  } catch (e) {
    ui.pushToast(describe(e), 'error');
  }
}

/** Which entry of the picker is in force: the language, and where it has two
 *  forms of address the one this person reads (their choice or the instance's). */
function isChosen(choice: LanguageChoice): boolean {
  return locale.value === choice.locale && (choice.formality === null || choice.formality === formality.value);
}

async function changeLanguage(choice: LanguageChoice) {
  if (isChosen(choice)) return;
  const previous = { locale: locale.value, formality: auth.user?.formality ?? null };
  // Optimistic UI: flip the language immediately. setLocale also writes
  // to localStorage so a subsequent logout/anonymous visit keeps the choice.
  locale.value = choice.locale;
  setLocale(choice.locale);
  if (choice.formality) setPersonalFormality(choice.formality);
  try {
    // A language with one form leaves the stored form of address alone.
    await accountApi.updateLocale(choice.locale, choice.formality ?? undefined);
    await auth.refreshMe();
    ui.pushToast(t('account.locale_saved'), 'success');
  } catch (e) {
    locale.value = previous.locale;
    setLocale(previous.locale);
    setPersonalFormality(previous.formality);
    ui.pushToast(t('account.locale_save_failed') + ' ' + describe(e), 'error');
  }
}

/* --- floating quick-nav with scroll-spy -------------------------------- */
// The list is unconditional: child panels render their own content, and
// useScrollSpy quietly skips ids whose elements aren't in the DOM yet.
// When those panels mount their content later (OIDC after a config fetch,
// WebAuthn after browser-support detection), the watch in the composable
// re-binds the observer.
// API tokens are for scripts and the desktop client. Shown from the start to
// staff; to a client only once the panel says a token can be made or exists.
const showApiTokens = ref(auth.user?.role !== 'client');

const sections = computed<QuickNavSection[]>(() => {
  const all: { id: string; labelKey: string }[] = [
    { id: 'profile', labelKey: 'account.section_profile' },
    ...(auth.user?.role === 'admin' ? [{ id: 'admin-nav', labelKey: 'account.admin_nav.title' }] : []),
    { id: 'password', labelKey: 'account.section_password' },
    { id: '2fa', labelKey: 'account.section_2fa' },
    { id: 'sessions', labelKey: 'account.section_sessions' },
    { id: 'api-tokens', labelKey: 'api_tokens.title' },
    { id: 'notifications', labelKey: 'notif_prefs.title' },
    { id: 'webauthn', labelKey: 'webauthn.title' },
    { id: 'oidc', labelKey: 'account_oidc.section_title' },
  ];
  return all.filter((entry) => entry.id !== 'api-tokens' || showApiTokens.value);
});

const sectionIds = computed(() => sections.value.map((s) => s.id));
const { active, lockTo } = useScrollSpy(() => sectionIds.value, {
  topOffsetPx: 80,
  bottomOffsetVh: 60,
});

function jumpTo(id: string) {
  lockTo(id);
  document.getElementById(id)?.scrollIntoView({
    behavior: 'smooth',
    block: 'start',
  });
}
</script>

<template>
  <div class="account-layout">
    <div class="account-prose fh-prose">
      <span class="fh-eyebrow fh-rise" data-stagger="1">{{ $t('account.title') }}</span>
      <h1 class="fh-display-md fh-rise" data-stagger="2">{{ auth.user?.display_name }}</h1>
      <p class="fh-rise email-line" data-stagger="2">
        <span class="fh-mono">{{ auth.user?.email }}</span>
        <span v-if="auth.user" class="role-pill">{{ $t(`account.role.${auth.user.role}`) }}</span>
      </p>

      <hr class="fh-rule" />

      <!-- Profile -->
      <section id="profile" class="account-section fh-rise" data-stagger="3">
        <h2 class="account-h2">{{ $t('account.section_profile') }}</h2>
        <div class="fh-field">
          <label class="fh-field-label" for="acc-display-name">{{ $t('common.display_name') }}</label>
          <input
            id="acc-display-name"
            v-model="displayName"
            class="fh-field-input"
            maxlength="120"
            @keydown.enter.prevent="saveDisplayName"
          />
          <span class="fh-field-help">{{ $t('account.display_name_help') }}</span>
          <div v-if="nameDirty" class="display-name-actions">
            <button type="button" class="fh-btn" :disabled="nameSaving" @click="saveDisplayName">
              {{ nameSaving ? $t('common.loading') : $t('common.save') }}
            </button>
            <button
              type="button"
              class="fh-btn-text"
              :disabled="nameSaving"
              @click="displayName = auth.user?.display_name ?? ''"
            >
              {{ $t('common.cancel') }}
            </button>
          </div>
        </div>

        <div class="fh-field">
          <!-- A label with no control labels nothing; name the button group. -->
          <span id="acct-language-label" class="fh-field-label">{{ $t('common.language') }}</span>
          <div class="locale-pick" role="group" aria-labelledby="acct-language-label">
            <!-- One entry per language, two where a language has two forms of
                 address: "Deutsch (Sie)" and "Deutsch (du)". -->
            <button
              v-for="choice in LANGUAGE_CHOICES"
              :key="`${choice.locale}-${choice.formality ?? ''}`"
              type="button"
              class="locale-opt"
              :class="{ active: isChosen(choice) }"
              :aria-pressed="isChosen(choice)"
              @click="changeLanguage(choice)"
            >
              {{ choice.name }}
            </button>
          </div>
          <span class="fh-field-help">{{ $t('account.language_help') }}</span>
        </div>

        <div class="fh-field">
          <label class="fh-field-label" for="acc-landing">
            {{ $t('account.landing.label') }}
          </label>
          <select
            id="acc-landing"
            class="fh-field-input"
            :value="landingPage"
            @change="changeLandingPage(($event.target as HTMLSelectElement).value || null)"
          >
            <option :value="''">{{ $t('account.landing.system_default') }}</option>
            <option v-for="name in landingOptions" :key="name" :value="name">
              {{ $t(LANDING_LABEL_KEYS[name]) }}
            </option>
          </select>
          <span class="fh-field-help">{{ $t('account.landing.help') }}</span>
        </div>
      </section>

      <!-- Admin sidebar collapse mode (admins only) -->
      <section v-if="auth.user?.role === 'admin'" id="admin-nav" class="account-section">
        <h2 class="account-h2">{{ $t('account.admin_nav.title') }}</h2>
        <div class="fh-field">
          <span id="acct-admin-nav-label" class="fh-field-label">{{ $t('account.admin_nav.label') }}</span>
          <div class="locale-pick" role="group" aria-labelledby="acct-admin-nav-label">
            <button
              type="button"
              class="locale-opt"
              :class="{ active: navMode === 'accordion' }"
              :aria-pressed="navMode === 'accordion'"
              @click="changeNavMode('accordion')"
            >
              {{ $t('account.admin_nav.mode.accordion') }}
            </button>
            <button
              type="button"
              class="locale-opt"
              :class="{ active: navMode === 'manual' }"
              :aria-pressed="navMode === 'manual'"
              @click="changeNavMode('manual')"
            >
              {{ $t('account.admin_nav.mode.manual') }}
            </button>
            <button
              type="button"
              class="locale-opt"
              :class="{ active: navMode === 'expanded' }"
              :aria-pressed="navMode === 'expanded'"
              @click="changeNavMode('expanded')"
            >
              {{ $t('account.admin_nav.mode.expanded') }}
            </button>
          </div>
          <span class="fh-field-help">{{ $t('account.admin_nav.help') }}</span>
        </div>
      </section>

      <!-- Email change (self-service - only when the admin enabled it; a pending
           change is shown, and can be cancelled, either way) -->
      <section v-if="auth.user?.can_change_own_email || pendingEmail" id="email" class="account-section">
        <h2 class="account-h2">{{ $t('account.section_email') }}</h2>
        <div v-if="pendingEmail" class="fh-notice pending-email" data-tone="info" data-testid="email-pending">
          <span>{{
            $t('account.email_change_pending_line', {
              email: pendingEmail.new_email,
              time: formatDate(pendingEmail.expires_at),
            })
          }}</span>
          <button
            type="button"
            class="fh-btn fh-btn-ghost"
            data-testid="email-pending-cancel"
            :disabled="pendingCancelling"
            @click="cancelPendingEmail"
          >
            {{ $t('account.email_change_cancel') }}
          </button>
        </div>
        <p v-if="auth.user?.can_change_own_email" class="fh-field-help" style="margin-bottom: var(--fh-space-3)">
          {{ $t('account.email_change_help') }}
        </p>
        <form v-if="auth.user?.can_change_own_email" @submit.prevent="changeEmail">
          <div class="fh-field">
            <label class="fh-field-label" for="acc-email-new">{{ $t('account.email_change_new') }}</label>
            <input
              id="acc-email-new"
              v-model="emailNew"
              class="fh-field-input"
              type="email"
              autocomplete="off"
              :placeholder="auth.user?.email"
            />
          </div>
          <div class="fh-field">
            <label class="fh-field-label" for="acc-email-pw">{{ $t('common.current_password') }}</label>
            <input
              id="acc-email-pw"
              v-model="emailPw"
              class="fh-field-input"
              type="password"
              autocomplete="current-password"
              required
            />
          </div>
          <div v-if="emailError" class="fh-notice" role="alert" data-tone="error">
            {{ emailError }}
          </div>
          <button class="fh-btn" :disabled="emailSubmitting || !emailNew">
            {{ emailSubmitting ? $t('common.loading') : $t('account.email_change_submit') }}
          </button>
        </form>
      </section>

      <!-- Password -->
      <section id="password" class="account-section">
        <h2 class="account-h2">{{ $t('account.section_password') }}</h2>
        <p class="fh-field-help" style="margin-bottom: var(--fh-space-3)">
          {{ $t('account.change_password_help') }}
        </p>
        <form @submit.prevent="changePassword">
          <div class="fh-field">
            <label class="fh-field-label" for="acc-cur">{{ $t('common.current_password') }}</label>
            <input
              id="acc-cur"
              v-model="currentPw"
              class="fh-field-input"
              type="password"
              autocomplete="current-password"
              required
            />
          </div>
          <div class="fh-field">
            <label class="fh-field-label" for="acc-new">{{ $t('common.new_password') }}</label>
            <input
              id="acc-new"
              v-model="newPw"
              class="fh-field-input"
              type="password"
              autocomplete="new-password"
              minlength="12"
              required
            />
            <PasswordStrength :password="newPw" />
          </div>
          <div v-if="pwError" class="fh-notice" role="alert" data-tone="error">{{ pwError }}</div>
          <button class="fh-btn" :disabled="pwSubmitting">
            {{ $t('account.change_password_submit') }}
          </button>
        </form>
      </section>

      <!-- 2FA -->
      <section id="2fa" class="account-section">
        <h2 class="account-h2">{{ $t('account.section_2fa') }}</h2>
        <div class="twofa-state">
          <div v-if="totpStatus?.enabled">
            <p class="twofa-on">
              <span class="dot" data-on />
              {{ $t('account.twofa_on') }}
            </p>
            <p class="fh-field-help">
              {{
                $t(
                  'account.twofa_recovery_remaining',
                  { n: totpStatus.recovery_codes_remaining },
                  totpStatus.recovery_codes_remaining,
                )
              }}
            </p>
            <RouterLink to="/account/2fa" class="fh-btn-ghost fh-btn">
              {{ $t('account.twofa_manage_cta') }} <span aria-hidden="true">→</span>
            </RouterLink>
          </div>
          <div v-else-if="totpLoadFailed" class="fh-notice" role="alert" data-tone="error">
            {{ $t('account.twofa_status_unavailable') }}
            <button type="button" class="fh-btn-text" @click="loadTotp">
              {{ $t('common.retry') }}
            </button>
          </div>
          <div v-else-if="totpStatus">
            <p class="twofa-off">
              <span class="dot" />
              {{ $t('account.twofa_off') }}
            </p>
            <RouterLink to="/account/2fa" class="fh-btn">
              {{ $t('account.twofa_setup_cta') }} <span aria-hidden="true">→</span>
            </RouterLink>
          </div>
        </div>
      </section>

      <!-- Sessions -->
      <section id="sessions" class="account-section">
        <h2 class="account-h2">{{ $t('account.section_sessions') }}</h2>
        <p class="fh-field-help">{{ $t('account.sessions_help') }}</p>
        <ul class="sessions">
          <SessionRow v-for="s in sessions" :key="s.id" :session="s" @revoke="revokeSession" />
        </ul>
        <button v-if="sessions.length > 1" type="button" class="fh-btn-text revoke-others" @click="onRevokeOthers">
          {{ $t('account.session_revoke_others') }}
        </button>

        <p v-if="showApiTokens" class="fh-field-help api-clients-note">
          {{ $t('account.api_clients_help') }}
          <a class="fh-link" href="#api-tokens" @click.prevent="jumpTo('api-tokens')">
            {{ $t('account.api_clients_jump') }}
          </a>
        </p>
      </section>

      <!-- API tokens -->
      <!-- Kept mounted (it loads what decides this), shown only to someone
           who may create a token or has one. -->
      <section v-show="showApiTokens" id="api-tokens" class="account-section">
        <ApiTokenPanel @relevant="showApiTokens = $event" />
      </section>

      <!-- Notification preferences -->
      <section id="notifications" class="account-section">
        <NotificationPreferences />
      </section>

      <!-- WebAuthn / passkeys -->
      <section id="webauthn" class="account-section">
        <WebAuthnPanel />
      </section>

      <!-- OIDC connect - child component renders its own <section>; wrap so
         the quick-nav has a stable anchor without touching the panel. -->
      <section id="oidc" class="account-anchor">
        <OIDCConnectPanel />
      </section>
    </div>

    <aside class="account-quicknav-rail">
      <!-- eslint-disable vue/attribute-hyphenation -- ariaLabel is a camelCase component prop on SectionQuickNav, not a native HTML attr; vue-tsc requires the prop's exact name -->
      <SectionQuickNav :sections="sections" :active="active" :ariaLabel="t('account.quicknav.aria')" @jump="jumpTo" />
      <!-- eslint-enable vue/attribute-hyphenation -->
    </aside>
  </div>
</template>

<style scoped>
.account-layout {
  display: grid;
  grid-template-columns: minmax(0, var(--fh-max-width-prose)) 12rem;
  gap: var(--fh-space-6);
  align-items: start;
  max-width: 56rem;
  margin: 0 auto;
}

.account-prose {
  /* fh-prose centers itself by default; inside the grid it sits in column 1. */
  margin: 0;
}

.account-quicknav-rail {
  position: sticky;
  top: calc(var(--fh-app-header-height) + var(--fh-space-3));
  /* Lift the rail to align with the first heading instead of the page eyebrow. */
  padding-top: var(--fh-space-5);
}

@media (max-width: 920px) {
  .account-layout {
    grid-template-columns: minmax(0, var(--fh-max-width-prose));
    max-width: var(--fh-max-width-prose);
  }
  .account-quicknav-rail {
    display: none;
  }
}

.email-line {
  display: inline-flex;
  align-items: baseline;
  gap: var(--fh-space-3);
  color: var(--fh-subtle);
}

.role-pill {
  font-family: var(--fh-font-mono);
  font-size: var(--fh-text-mono-sm);
  letter-spacing: 0.08em;
  text-transform: uppercase;
  color: var(--fh-accent);
  border: 1px solid var(--fh-accent);
  padding: 1px 6px;
}

.account-section,
.account-anchor {
  /* Keep the heading clear of the sticky AppHeader after click-scroll. */
  scroll-margin-top: calc(var(--fh-app-header-height) + var(--fh-space-3));
}

.account-section {
  margin: var(--fh-space-5) 0;
  padding-top: var(--fh-space-4);
  border-top: 1px solid var(--fh-hairline);
}

.pending-email {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: var(--fh-space-3);
  margin-bottom: var(--fh-space-3);
}

.account-section:first-of-type {
  border-top: none;
}

.account-h2 {
  font-family: var(--fh-font-display);
  font-size: 1.5rem;
  font-weight: 400;
  letter-spacing: -0.01em;
  margin: 0 0 var(--fh-space-3);
  color: var(--fh-ink);
}

.display-name-actions {
  display: flex;
  gap: var(--fh-space-3);
  margin-top: var(--fh-space-2);
  align-items: baseline;
}

.locale-pick {
  display: inline-flex;
  gap: var(--fh-space-3);
  margin-top: var(--fh-space-1);
}

.locale-opt {
  background: none;
  border: 1px solid var(--fh-hairline-strong);
  font: inherit;
  color: var(--fh-ink);
  padding: var(--fh-space-1) var(--fh-space-3);
  cursor: pointer;
  border-radius: var(--fh-radius-sm);
  transition: all var(--fh-duration-fast) var(--fh-easing);
}

.locale-opt.active {
  background: var(--fh-ink);
  color: var(--fh-paper);
  border-color: var(--fh-ink);
}

.twofa-state .dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--fh-subtle-soft);
  margin-right: var(--fh-space-2);
  vertical-align: middle;
}

.twofa-state .dot[data-on] {
  background: var(--fh-success);
}

.twofa-on,
.twofa-off {
  margin-bottom: var(--fh-space-3);
}

.sessions {
  list-style: none;
  padding: 0;
  margin: 0;
}

.api-clients-note {
  margin-top: var(--fh-space-3);
}

.api-clients-note .fh-link {
  color: var(--fh-accent);
  text-decoration: none;
  white-space: nowrap;
}

.api-clients-note .fh-link:hover {
  color: var(--fh-accent-hover);
  text-decoration: underline;
}
</style>
