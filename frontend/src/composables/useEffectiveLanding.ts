import type { MeResponse } from '@/types/api';

/** Pickable landing route names, in the Account picker's order. The backend
 *  validates the saved value against `services/account_prefs.py
 *  ALLOWED_LANDING_ROUTES`; `backend/tests/test_frontend_backend_parity.py`
 *  reads both. Single source of truth for the SPA. */
export const ALLOWED_LANDING_ROUTES = ['home', 'outbox', 'inbox', 'share-create', 'account'] as const;

export type LandingRouteName = (typeof ALLOWED_LANDING_ROUTES)[number];

/** The Account picker's label for each route. */
export const LANDING_LABEL_KEYS: Record<LandingRouteName, string> = {
  home: 'account.landing.home',
  outbox: 'account.landing.outbox',
  inbox: 'account.landing.inbox',
  'share-create': 'account.landing.share_create',
  account: 'account.landing.account',
};

/** Map a route name to its URL path. Used to resolve the user's saved
 *  preference into something `router.push()` understands. */
const ROUTE_NAME_TO_PATH: Record<LandingRouteName, string> = {
  home: '/',
  outbox: '/outbox',
  inbox: '/inbox',
  'share-create': '/share/new',
  account: '/account',
};

/** Where a person lands when nothing else decides it. */
const FALLBACK_LANDING: LandingRouteName = 'inbox';

/** Resolve the path the user should land on when there's no explicit
 *  redirect intent (no `?redirect=` query param). This is the sole owner
 *  of post-login landing resolution; the backend only validates the saved
 *  value against `services/account_prefs.ALLOWED_LANDING_ROUTES`.
 *
 *  Priority:
 *    1. Saved pref if reachable. ("home" is reachable only when
 *       `home_page_enabled` is true.)
 *    2. Else home if the admin switched the start page on.
 *    3. Else Received: what was sent to this person is the reason they came.
 *       It was the new-share form, and before the start page was off by
 *       default an empty page with their name and role (F-014).
 */
export function effectiveLandingPath(user: MeResponse | null): string {
  if (!user) return '/';

  const pref = user.default_landing_page as LandingRouteName | null;
  if (pref) {
    if (pref === 'home') {
      return user.home_page_enabled ? '/' : ROUTE_NAME_TO_PATH[FALLBACK_LANDING];
    }
    if (ALLOWED_LANDING_ROUTES.includes(pref)) {
      return ROUTE_NAME_TO_PATH[pref];
    }
    // Stale / unknown pref → fall through to defaults.
  }
  if (user.home_page_enabled) return '/';
  return ROUTE_NAME_TO_PATH[FALLBACK_LANDING];
}
