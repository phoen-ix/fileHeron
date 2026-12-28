import { ref } from 'vue';
import { createI18n } from 'vue-i18n';

import type { Formality, Locale } from '@/types/api';

import deDu from './locales/de-du.json';
import de from './locales/de.json';
import en from './locales/en.json';

type Messages = typeof en;
/** An overlay holds only the texts that differ from its language. */
interface Overlay {
  [key: string]: string | Overlay;
}

interface Language {
  /** What an account's `locale` holds. */
  code: Locale;
  /** Its own name, and the two letters a compact switcher shows. */
  name: string;
  short: string;
  /** The tag `Intl` formats dates and numbers with. German dates are written
   *  the same in Austria and Germany; the German month names are the owner's
   *  choice. */
  intl: string;
  /** How a date's month is written: 'short' gives "Dec 27, 2026", '2-digit'
   *  the all-numeric "27.12.2026" German uses in business letters. */
  month: 'short' | '2-digit';
  /** What a search field's placeholder contains in this language: how the
   *  "/" shortcut finds the page's search field. */
  searchWord: string;
  messages: Messages;
  /** A language with two forms of address (German "Sie" / "du"): the informal
   *  wording as an overlay on `messages`, and what a picker calls the two. */
  informal?: { overlay: Overlay; formalName: string; informalName: string };
}

/** The web app's ONE list of languages. Pickers, the date format, the legal
 *  pages' tabs and the type of a locale are all read from here; adding a
 *  language is one entry (and its file) - `docs/adding-a-language.md`. A
 *  language whose file is incomplete falls back to English text by text. */
export const LANGUAGES: readonly Language[] = [
  { code: 'en', name: 'English', short: 'EN', intl: 'en-US', month: 'short', searchWord: 'search', messages: en },
  {
    code: 'de',
    name: 'Deutsch',
    short: 'DE',
    intl: 'de-DE',
    month: '2-digit',
    searchWord: 'such',
    messages: de,
    informal: { overlay: deDu, formalName: 'Deutsch (Sie)', informalName: 'Deutsch (du)' },
  },
];

export const SUPPORTED_LOCALES: readonly Locale[] = LANGUAGES.map((l) => l.code);
export type SupportedLocale = Locale;

const BASE: Locale = 'en';
const byCode = (code: string): Language | undefined => LANGUAGES.find((l) => l.code === code);

/** The `Intl` tag of a language and how it writes a month; English for
 *  anything that is not one. */
export function intlLocale(locale: string | null | undefined): string {
  return (byCode(locale ?? '') ?? LANGUAGES[0]).intl;
}

export function monthStyle(locale: string | null | undefined): 'short' | '2-digit' {
  return (byCode(locale ?? '') ?? LANGUAGES[0]).month;
}

const LOCALE_STORAGE_KEY = 'fh.locale';
const FORMALITY_STORAGE_KEY = 'fh.formality';

function isSupported(value: string | null | undefined): value is SupportedLocale {
  return !!value && byCode(value) !== undefined;
}

function stored(key: string): string | null {
  if (typeof window === 'undefined') return null;
  try {
    return window.localStorage?.getItem(key) ?? null;
  } catch {
    return null; // private mode / disabled storage
  }
}

function store(key: string, value: string): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage?.setItem(key, value);
  } catch {
    /* storage unavailable; the in-memory change still applies */
  }
}

function detectInitialLocale(): SupportedLocale {
  // Priority: localStorage (last explicit choice) → browser language → EN.
  // The user's saved server preference (User.locale) overrides this on
  // login via the auth store; see main.ts.
  const last = stored(LOCALE_STORAGE_KEY);
  if (isSupported(last)) return last;
  if (typeof navigator !== 'undefined') {
    const lang = navigator.language?.toLowerCase().slice(0, 2);
    if (isSupported(lang)) return lang;
  }
  return BASE;
}

const initialLocale = detectInitialLocale();

export const i18n = createI18n({
  legacy: false,
  globalInjection: true,
  locale: initialLocale,
  fallbackLocale: BASE,
  messages: Object.fromEntries(LANGUAGES.map((l) => [l.code, l.messages])) as Record<Locale, Messages>,
});

/* --- "Sie" or "du" ------------------------------------------------------- */

function merged(base: Overlay, overlay: Overlay): Overlay {
  const out: Overlay = { ...base };
  for (const [key, value] of Object.entries(overlay)) {
    const below = out[key];
    out[key] = typeof value === 'object' && typeof below === 'object' ? merged(below, value) : value;
  }
  return out;
}

const informalMessages = new Map<Locale, Messages>();
for (const lang of LANGUAGES) {
  if (lang.informal) {
    informalMessages.set(lang.code, merged(lang.messages, lang.informal.overlay) as unknown as Messages);
  }
}

// The person's own choice (their account), and what the instance says for
// everyone who made none - which is also every visitor who is not signed in.
// Until the server has answered, the last form this browser showed.
let personal: Formality | null = null;
let instanceDefault: Formality = stored(FORMALITY_STORAGE_KEY) === 'informal' ? 'informal' : 'formal';

/** The form of address in force. The language stays `de` either way - only
 *  the wording of the texts that address the reader is swapped - so every
 *  check on the language, `<html lang>` and every date format is untouched. */
export const formality = ref<Formality>(instanceDefault);

function applyFormality(): void {
  const next = personal ?? instanceDefault;
  formality.value = next;
  store(FORMALITY_STORAGE_KEY, next);
  for (const lang of LANGUAGES) {
    const informal = informalMessages.get(lang.code);
    if (informal) i18n.global.setLocaleMessage(lang.code, next === 'informal' ? informal : lang.messages);
  }
}

/** The signed-in person's choice; null = they follow the instance. */
export function setPersonalFormality(choice: Formality | null | undefined): void {
  personal = choice ?? null;
  applyFormality();
}

/** What the instance says (the public config's `formality_default`). */
export function setInstanceFormality(value: Formality | undefined): void {
  instanceDefault = value ?? 'formal';
  applyFormality();
}

applyFormality();

/** What a language picker offers: one entry per language, two where a
 *  language has two forms of address. */
export interface LanguageChoice {
  locale: Locale;
  formality: Formality | null;
  name: string;
}

export const LANGUAGE_CHOICES: readonly LanguageChoice[] = LANGUAGES.flatMap((l): LanguageChoice[] =>
  l.informal
    ? [
        { locale: l.code, formality: 'formal', name: l.informal.formalName },
        { locale: l.code, formality: 'informal', name: l.informal.informalName },
      ]
    : [{ locale: l.code, formality: null, name: l.name }],
);

// `setLocale` keeps <html lang> in step, but nothing set it for the INITIAL
// locale - index.html ships lang="en" and only a language SWITCH corrected it.
// An anonymous German visitor therefore got a German login page inside an
// English document: wrong screen-reader voice and pronunciation, wrong
// hyphenation, wrong browser translation offer (audit 2026-07-30,
// fe-i18n-a11y-10).
if (typeof document !== 'undefined') {
  document.documentElement.lang = initialLocale;
}

export function setLocale(locale: SupportedLocale) {
  i18n.global.locale.value = locale;
  document.documentElement.lang = locale;
  // Persist so the same browser shows the same language on next load -
  // both for anonymous visitors (Login etc.) and as a fallback for
  // returning authenticated users before User.locale loads.
  store(LOCALE_STORAGE_KEY, locale);
}
