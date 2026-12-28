/* Who a file's share went to is worded by the page. The server sent the line
 * ready-made in English - "Anna (client), Team (group), +2 more" - and File
 * history and Quarantine printed it on a German page too. */
import { createI18n } from 'vue-i18n';
import { describe, expect, it } from 'vitest';

import de from '@/i18n/locales/de.json';
import en from '@/i18n/locales/en.json';
import { recipientsLine } from '@/utils/recipientsLine';

function reader(locale: 'en' | 'de') {
  return createI18n({ legacy: false, locale, fallbackLocale: 'en', messages: { en, de } }).global.t;
}

const ALL = { user_name: 'Anna', user_role: 'client', group_name: 'Team', more: 2 } as const;
const NOBODY = { user_name: null, user_role: null, group_name: null, more: 0 };

describe('recipientsLine', () => {
  it('names the person with their role, the group and how many more, in English', () => {
    expect(recipientsLine(reader('en'), ALL)).toBe('Anna (Client), Team (group), +2 more');
  });

  it('says the same in German, with no English word and no role code left', () => {
    expect(recipientsLine(reader('de'), ALL)).toBe('Anna (Kunde), Team (Gruppe), +2 weitere');
  });

  it('leaves out what is not there', () => {
    expect(recipientsLine(reader('en'), { ...ALL, group_name: null, more: 0 })).toBe('Anna (Client)');
    expect(recipientsLine(reader('en'), { ...NOBODY, group_name: 'Team' })).toBe('Team (group)');
  });

  it('says so when a share names nobody', () => {
    expect(recipientsLine(reader('en'), NOBODY)).toBe('(no recipients)');
    expect(recipientsLine(reader('de'), NOBODY)).toBe('(keine Empfänger)');
  });
});
