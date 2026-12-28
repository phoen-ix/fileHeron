/* Pinia store for instance-wide site config (the response of
 * /api/config-public). Hydrated once at app bootstrap so display-time
 * code - most importantly the `formatInSiteTime` helper in
 * utils/datetime.ts - can read the admin-set timezone synchronously
 * without re-fetching per render.
 *
 * Distinct from `auth.ts` (which is per-user) because the values here
 * are instance-wide and must be available pre-login (anonymous login
 * page renders MOTD + OIDC provider list + timestamps in any embedded
 * content).
 */
import { defineStore } from 'pinia';

import { setInstanceFormality } from '@/i18n';
import { ref } from 'vue';

import {
  getPublicConfig,
  type PublicBranding,
  type PublicConfigResponse,
  type PublicLegal,
  type PublicProvider,
} from '@/api/oidc';

const DEFAULT_TIMEZONE = 'UTC';

const EMPTY_BRANDING: PublicBranding = {
  logo_url: null,
  link_url: null,
  show_header: false,
  show_login: false,
  show_public: false,
  powered_by: true,
};
const EMPTY_LEGAL: PublicLegal = { imprint_enabled: false, privacy_enabled: false };

export const useSiteStore = defineStore('site', () => {
  const appName = ref<string>('file:Heron');
  const providers = ref<PublicProvider[]>([]);
  const motd = ref<{ text: string } | null>(null);
  const timezone = ref<string>(DEFAULT_TIMEZONE);
  const branding = ref<PublicBranding>({ ...EMPTY_BRANDING });
  const legal = ref<PublicLegal>({ ...EMPTY_LEGAL });
  const maintenance = ref<{ enabled: boolean; message: string } | null>(null);
  /** Live server ceiling for a single-POST upload. The client used to decide
   *  direct vs resumable from a build-time constant (audit #2). */
  const maxDirectUploadBytes = ref<number>(100 * 1024 * 1024);
  /** An admin switched passkey sign-in on: the login page offers a passkey
   *  alone, and a passkey counts as 2FA. */
  const passkeySignin = ref(false);
  const loaded = ref(false);

  function _apply(cfg: PublicConfigResponse) {
    appName.value = cfg.app_name;
    // How everyone is addressed who has not chosen a form themselves.
    setInstanceFormality(cfg.formality_default);
    providers.value = cfg.providers;
    motd.value = cfg.motd ?? null;
    timezone.value = cfg.site_timezone || DEFAULT_TIMEZONE;
    branding.value = cfg.branding ?? { ...EMPTY_BRANDING };
    legal.value = cfg.legal ?? { ...EMPTY_LEGAL };
    maintenance.value = cfg.maintenance ?? null;
    if (cfg.max_direct_upload_bytes) maxDirectUploadBytes.value = cfg.max_direct_upload_bytes;
    passkeySignin.value = cfg.passkey_signin === true;
    loaded.value = true;
  }

  async function loadConfig(): Promise<void> {
    try {
      const { data } = await getPublicConfig();
      _apply(data);
    } catch {
      // Fail-open: SPA still renders with defaults if /api/config-public
      // is briefly unreachable. Real auth-required surfaces will surface
      // their own errors when the user navigates.
    }
  }

  return {
    appName,
    providers,
    motd,
    timezone,
    branding,
    legal,
    maintenance,
    maxDirectUploadBytes,
    passkeySignin,
    loaded,
    loadConfig,
  };
});
