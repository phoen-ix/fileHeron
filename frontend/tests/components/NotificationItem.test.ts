/* A discard of files added to a live share is announced under the
 * share_rejected category with `outcome: added_files_discarded`. The bell said
 * "Share rejected" for it, though the share itself stayed live. */
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { describe, expect, it } from 'vitest';

import de from '@/i18n/locales/de.json';
import en from '@/i18n/locales/en.json';

import NotificationItem from '@/components/NotificationItem.vue';

function headline(payload: Record<string, unknown>, locale: 'en' | 'de' = 'en') {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale, fallbackLocale: 'en', messages: { en, de } });
  const item = {
    id: 1,
    category: 'share_rejected' as const,
    payload,
    link_url: '/share/abc',
    created_at: new Date().toISOString(),
    read_at: null,
  };
  return mount(NotificationItem, { props: { item }, global: { plugins: [i18n] } })
    .find('.notif-headline')
    .text();
}

describe('NotificationItem share_rejected', () => {
  it('says the added files were discarded, not that the share was rejected', () => {
    expect(headline({ outcome: 'added_files_discarded' })).toBe(
      en.notif_bell.headline.share_rejected.added_files_discarded,
    );
    expect(headline({ outcome: 'added_files_discarded' }, 'de')).toBe(
      de.notif_bell.headline.share_rejected.added_files_discarded,
    );
  });

  it('a share-level rejection (no outcome) keeps "Share rejected"', () => {
    expect(headline({ subject: 'Q4' })).toBe(en.notif_bell.headline.share_rejected.generic);
  });
});
