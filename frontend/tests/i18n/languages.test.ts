import { afterEach, describe, expect, it } from 'vitest';

import {
  LANGUAGES,
  LANGUAGE_CHOICES,
  SUPPORTED_LOCALES,
  formality,
  i18n,
  intlLocale,
  setInstanceFormality,
  setLocale,
  setPersonalFormality,
} from '@/i18n';
import deDu from '@/i18n/locales/de-du.json';
import de from '@/i18n/locales/de.json';

interface Tree {
  [key: string]: string | Tree;
}

function leaves(tree: Tree, prefix = ''): [string, string][] {
  return Object.entries(tree).flatMap(([key, value]) =>
    typeof value === 'string' ? [[prefix + key, value] as [string, string]] : leaves(value, `${prefix}${key}.`),
  );
}

const t = (key: string) => i18n.global.t(key);

afterEach(() => {
  setPersonalFormality(null);
  setInstanceFormality('formal');
  setLocale('en');
});

describe('the one list of languages', () => {
  it('is what every other name for a language is read from', () => {
    expect(SUPPORTED_LOCALES).toEqual(LANGUAGES.map((l) => l.code));
    expect(Object.keys(i18n.global.messages.value).sort()).toEqual([...SUPPORTED_LOCALES].sort());
    for (const lang of LANGUAGES) expect(intlLocale(lang.code)).toBe(lang.intl);
  });

  it('offers one entry per language, and two where a language has two forms of address', () => {
    expect(LANGUAGE_CHOICES.map((c) => c.name)).toEqual(['English', 'Deutsch (Sie)', 'Deutsch (du)']);
    expect(LANGUAGE_CHOICES.map((c) => [c.locale, c.formality])).toEqual([
      ['en', null],
      ['de', 'formal'],
      ['de', 'informal'],
    ]);
  });
});

describe('"Sie" and "du"', () => {
  it('reads German formally until the instance or the person says otherwise', () => {
    setLocale('de');
    expect(formality.value).toBe('formal');
    expect(t('login.password_placeholder')).toBe('Ihr Passwort');

    setInstanceFormality('informal');
    expect(t('login.password_placeholder')).toBe('Dein Passwort');
    // A text that addresses nobody is the same in both.
    expect(t('common.cancel')).toBe(de.common.cancel);
  });

  it("lets the person's own choice win over the instance's, in both directions", () => {
    setLocale('de');
    setInstanceFormality('informal');
    setPersonalFormality('formal');
    expect(t('login.password_placeholder')).toBe('Ihr Passwort');

    setInstanceFormality('formal');
    setPersonalFormality('informal');
    expect(t('login.password_placeholder')).toBe('Dein Passwort');

    // Signing out: the next visitor follows the instance again.
    setPersonalFormality(null);
    expect(t('login.password_placeholder')).toBe('Ihr Passwort');
  });

  it('never changes the language itself: the locale stays "de" in both forms', () => {
    setLocale('de');
    setInstanceFormality('informal');
    expect(i18n.global.locale.value).toBe('de');
    expect(document.documentElement.lang).toBe('de');
  });

  it('leaves English alone', () => {
    setInstanceFormality('informal');
    expect(t('login.password_placeholder')).toBe('Your password');
  });
});

describe('the informal overlay', () => {
  const base = new Map(leaves(de));
  const overlay = leaves(deDu);

  it('holds only texts the German file has, and only where the wording differs', () => {
    expect(overlay.length).toBeGreaterThan(200);
    for (const [key, text] of overlay) {
      expect(base.has(key), `${key} is not a key of de.json`).toBe(true);
      expect(text, `${key} is the same in both forms`).not.toBe(base.get(key));
    }
  });

  it('keeps every placeholder and plural form of the text it replaces', () => {
    const shape = (s: string) => [[...s.matchAll(/\{[^}]+\}/g)].map((m) => m[0]).sort(), s.split(' | ').length];
    for (const [key, text] of overlay) expect(shape(text), key).toEqual(shape(base.get(key) ?? ''));
  });

  it('addresses nobody with "du" in the formal file, and nobody with "Sie" in the overlay', () => {
    const informal = /\b(du|dich|dir|dein|deine|deiner|deinem|deinen|deines)\b/i;
    // A placeholder such as {dir} is a name, not a word of the sentence.
    const words = (text: string) => text.replace(/\{[^}]+\}/g, '');
    // The one sentence that names both words: the setting that chooses.
    const names_both = new Set(['admin_advanced.help.branding.informal_default']);
    for (const [key, text] of base) {
      if (!names_both.has(key)) expect(informal.test(words(text)), `${key}: ${text}`).toBe(false);
    }
    // "Ihnen" and the inflected "Ihre…" are always the formal address; a bare
    // "Sie"/"Ihr" can also open a sentence about a thing ("Sie wird …").
    const formal = /\bIhnen\b|\bIhre[mnrs]?\b/;
    for (const [key, text] of overlay) expect(formal.test(text), `${key}: ${text}`).toBe(false);
  });
});
