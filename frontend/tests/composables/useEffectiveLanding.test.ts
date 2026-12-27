/* Where a person lands after signing in. The first page every new account saw
 * was the start page - a name, a role and two links - and with it switched off
 * the fallback was the new-share form, which a client who came to fetch files
 * does not want (promotion analysis, F-014). The fallback is Received now, and
 * the start page is the landing only where an admin switched it on. */
import { describe, expect, it } from 'vitest';

import { effectiveLandingPath } from '@/composables/useEffectiveLanding';
import type { MeResponse } from '@/types/api';

function user(over: Partial<MeResponse>): MeResponse {
  return { home_page_enabled: false, default_landing_page: null, ...over } as MeResponse;
}

describe('effectiveLandingPath', () => {
  it('sends a person with no preference to Received', () => {
    expect(effectiveLandingPath(user({}))).toBe('/inbox');
  });

  it('uses the start page only where the admin switched it on', () => {
    expect(effectiveLandingPath(user({ home_page_enabled: true }))).toBe('/');
  });

  it('honours a saved preference', () => {
    expect(effectiveLandingPath(user({ default_landing_page: 'outbox' }))).toBe('/outbox');
    expect(effectiveLandingPath(user({ default_landing_page: 'share-create', home_page_enabled: true }))).toBe(
      '/share/new',
    );
    expect(effectiveLandingPath(user({ default_landing_page: 'home', home_page_enabled: true }))).toBe('/');
  });

  it('falls back to Received when the preferred start page was switched off, or the preference is unknown', () => {
    expect(effectiveLandingPath(user({ default_landing_page: 'home' }))).toBe('/inbox');
    expect(effectiveLandingPath(user({ default_landing_page: 'somewhere-else' }))).toBe('/inbox');
  });

  it('has nowhere to send someone who is not signed in', () => {
    expect(effectiveLandingPath(null)).toBe('/');
  });
});
