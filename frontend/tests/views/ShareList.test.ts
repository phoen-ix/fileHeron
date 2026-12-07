/* /outbox and /inbox are separate routes and App.vue keys its view on the
 * path, so each list is one box for its life. The view derived its box from
 * the GLOBAL route instead, and App.vue's out-in transition keeps the departing
 * list mounted: a click on a Received row (route.name leaves 'inbox') flipped
 * that list to Sent, repainted its title and fired GET /api/shares for the
 * other box during the fade (audit 2026-12, F2-20). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { describe, expect, it, vi } from 'vitest';
import { reactive } from 'vue';

import en from '@/i18n/locales/en.json';

const listShares = vi.hoisted(() => vi.fn());
vi.mock('@/api/shares', () => ({ listShares, bulkExpireShares: vi.fn() }));
vi.mock('@/api/groups', () => ({ listMyGroups: vi.fn(), listRecipientTargetGroups: vi.fn() }));
vi.mock('@/api/users', () => ({ searchUsers: vi.fn() }));
const route = vi.hoisted(() => ({ current: null as null | { name: string } }));
vi.mock('vue-router', () => ({
  useRoute: () => route.current,
  useRouter: () => ({ push: vi.fn() }),
}));

import ShareList from '@/views/ShareList.vue';

describe('ShareList', () => {
  it('stays the list it was mounted as while the route moves on', async () => {
    route.current = reactive({ name: 'inbox' });
    listShares.mockReset().mockResolvedValue({ data: { items: [], total: 0 } });
    setActivePinia(createPinia());
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
    const w = mount(ShareList, {
      global: { plugins: [i18n], stubs: { RouterLink: { template: '<a><slot /></a>' } } },
    });
    await flushPromises();
    expect(listShares).toHaveBeenCalledTimes(1);
    expect(listShares.mock.calls[0]?.[0]).toMatchObject({ box: 'inbox' });

    route.current.name = 'share-detail';
    await flushPromises();
    expect(listShares).toHaveBeenCalledTimes(1);
    expect(w.find('h1').text()).toBe(en.share_list.title.inbox);
  });
});
