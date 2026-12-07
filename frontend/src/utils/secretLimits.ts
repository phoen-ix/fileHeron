import type { SecretLimitsResponse } from '@/types/api';
import { siteLocalIsoToEpochMs } from '@/utils/datetime';

/** What the compose pages fall back to before `/me` has said - the backend's
 *  shipped defaults. One copy: the secret and request compose pages each
 *  hard-coded it (audit 2026-11-08); the server enforces its own values either
 *  way. */
export const DEFAULT_SECRET_LIMITS: SecretLimitsResponse = {
  max_views: 100,
  max_expiry_days: 90,
  max_lifetime_days: 90,
  passphrase_failure_mode: 'lock',
  passphrase_max_failures: 10,
};

/** The server's bounds on what a secret form sends (`services/secret.py`
 *  MAX_CONTENT_CHARS and the schemas' Field limits), which the forms check
 *  before sending - a form that let through what the API answers 422 for, or
 *  blocked what it accepts, would be one copy out of date.
 *  `backend/tests/test_frontend_backend_parity.py` reads both sides. */
export const MAX_CONTENT_CHARS = 10_000;
export const MIN_PASSPHRASE_CHARS = 8;

const DAY_MS = 24 * 60 * 60 * 1000;

type Translate = (key: string, named?: Record<string, unknown>) => string;

/** The blockers the secret, request and answer forms share, so each says the
 *  same thing for the same mistake. Each returns the message, or null. */
export function contentBlocker(t: Translate, content: string): string | null {
  if (!content) return t('secrets.create.blockers.no_content');
  if (content.length > MAX_CONTENT_CHARS) return t('secrets.create.blockers.too_long');
  return null;
}

export function passphraseBlocker(t: Translate, passphrase: string, repeat: string): string | null {
  if (!passphrase) return null;
  if (passphrase.length < MIN_PASSPHRASE_CHARS) {
    return t('secrets.create.blockers.passphrase_short', { n: MIN_PASSPHRASE_CHARS });
  }
  if (passphrase !== repeat) return t('secrets.create.blockers.passphrase_mismatch');
  return null;
}

/** A picked expiry (a site-local wall-clock string; null = none, undefined =
 *  not chosen yet, both handled by the caller) must lie ahead and within the
 *  admin's ceiling - with a minute of slack for the time spent on the form. */
export function expiryBlocker(t: Translate, siteLocal: string | null | undefined, maxDays: number): string | null {
  if (typeof siteLocal !== 'string') return null;
  const at = siteLocalIsoToEpochMs(siteLocal);
  if (at <= Date.now()) return t('secrets.create.blockers.expiry_past');
  if (at > Date.now() + maxDays * DAY_MS + 60_000)
    return t('secrets.create.blockers.expiry_too_far', { days: maxDays });
  return null;
}
