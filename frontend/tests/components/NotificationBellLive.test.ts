/* The notifications stream names its frames `notification`, and an EventSource
 * hands a named frame only to a listener of that name. The bell asks useSSE for
 * them by name; mounted here with the real composable, so a bell that stopped
 * asking would no longer see a new notification arrive. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

vi.mock('@/api/notifications', () => ({
  listNotifications: vi.fn(() => Promise.resolve({ data: { items: [], unread_count: 0 } })),
  getStreamToken: vi.fn(() => Promise.resolve({ data: { token: 't' } })),
  deleteNotification: vi.fn(),
  deleteAllNotifications: vi.fn(),
}));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }));

import NotificationBell from '@/components/NotificationBell.vue';
import { useAuthStore } from '@/stores/auth';
import { useNotificationsStore } from '@/stores/notifications';
import type { MeResponse } from '@/types/api';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('NotificationBell - live stream', () => {
  it('takes a notification frame into the list', async () => {
    const streams: EventTarget[] = [];
    vi.stubGlobal(
      'EventSource',
      class extends EventTarget {
        constructor() {
          super();
          streams.push(this);
        }
        close() {
          /* nothing to release */
        }
      },
    );
    setActivePinia(createPinia());
    useAuthStore().user = { id: 1, role: 'client', requires_2fa: false } as MeResponse;
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
    const w = mount(NotificationBell, { global: { plugins: [i18n] } });
    await flushPromises();
    expect(streams).toHaveLength(1);

    const item = { id: 41, category: 'share_received', title: 'New share', body: '', link_url: null, read_at: null };
    streams[0].dispatchEvent(new MessageEvent('notification', { data: JSON.stringify(item), lastEventId: '41' }));

    const store = useNotificationsStore();
    expect(store.items.map((i) => i.id)).toEqual([41]);
    expect(store.unreadCount).toBe(1);
    w.unmount();
  });
});
