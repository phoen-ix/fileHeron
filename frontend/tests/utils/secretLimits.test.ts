/* The blockers the secret, request and answer forms share - one copy, so the
 * three forms cannot drift apart on the same mistake (audit 2026-12, F2-21). */
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it } from 'vitest';

import {
  contentBlocker,
  expiryBlocker,
  MAX_CONTENT_CHARS,
  MIN_PASSPHRASE_CHARS,
  passphraseBlocker,
} from '@/utils/secretLimits';

const t = (key: string, named?: Record<string, unknown>) => (named ? `${key} ${JSON.stringify(named)}` : key);
const B = 'secrets.create.blockers';

describe('contentBlocker', () => {
  it('asks for a text, refuses one past the cap and takes one at it', () => {
    expect(contentBlocker(t, '')).toBe(`${B}.no_content`);
    expect(contentBlocker(t, 'x'.repeat(MAX_CONTENT_CHARS + 1))).toBe(`${B}.too_long`);
    expect(contentBlocker(t, 'x'.repeat(MAX_CONTENT_CHARS))).toBeNull();
  });
});

describe('passphraseBlocker', () => {
  it('is silent without a passphrase, and checks length before the repeat', () => {
    expect(passphraseBlocker(t, '', 'anything')).toBeNull();
    const short = 'x'.repeat(MIN_PASSPHRASE_CHARS - 1);
    expect(passphraseBlocker(t, short, short)).toBe(`${B}.passphrase_short {"n":${String(MIN_PASSPHRASE_CHARS)}}`);
    const ok = 'x'.repeat(MIN_PASSPHRASE_CHARS);
    expect(passphraseBlocker(t, ok, `${ok}y`)).toBe(`${B}.passphrase_mismatch`);
    expect(passphraseBlocker(t, ok, ok)).toBeNull();
  });
});

describe('expiryBlocker', () => {
  // The wall-clock string is read in the site timezone, from the site store.
  beforeEach(() => setActivePinia(createPinia()));
  const inDays = (d: number) => new Date(Date.now() + d * 86_400_000).toISOString().slice(0, 16);

  it('leaves "none" and "not chosen" to the caller', () => {
    expect(expiryBlocker(t, null, 90)).toBeNull();
    expect(expiryBlocker(t, undefined, 90)).toBeNull();
  });

  it('refuses a past time and one beyond the ceiling', () => {
    expect(expiryBlocker(t, '2000-01-01T00:00', 90)).toBe(`${B}.expiry_past`);
    expect(expiryBlocker(t, inDays(10), 3)).toBe(`${B}.expiry_too_far {"days":3}`);
    expect(expiryBlocker(t, inDays(2), 3)).toBeNull();
  });
});
