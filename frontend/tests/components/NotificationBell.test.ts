/* The bell loads the notifications and opens their live stream as soon as
 * someone is signed in. Both are closed to a person who must still enrol in
 * two-factor (403 TWOFA_SETUP_REQUIRED), so on the enrolment page - the only
 * page they can reach - the bell asked anyway, was refused, and kept asking
 * (found by the forced-enrolment use case, 2026-11-21). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({
  listNotifications: vi.fn(),
  getStreamToken: vi.fn(),
  deleteNotification: vi.fn<(id: number) => Promise<unknown>>(),
}));
vi.mock('@/api/notifications', () => ({
  listNotifications: (p: unknown) => api.listNotifications(p),
  getStreamToken: () => api.getStreamToken(),
  deleteNotification: (id: number) => api.deleteNotification(id),
  deleteAllNotifications: vi.fn(),
}));
const sse = vi.hoisted(() => ({ start: vi.fn(), stop: vi.fn() }));
vi.mock('@/composables/useSSE', () => ({
  useSSE: () => ({ start: sse.start, stop: sse.stop, connected: ref(false), givenUp: ref(false) }),
}));
const push = vi.hoisted(() => vi.fn());
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }));

import NotificationBell from '@/components/NotificationBell.vue';
import { useAuthStore } from '@/stores/auth';
import type { MeResponse } from '@/types/api';

function mountBell(user: Partial<MeResponse>) {
  setActivePinia(createPinia());
  const auth = useAuthStore();
  auth.user = { id: 1, role: 'client', ...user } as MeResponse;
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return { w: mount(NotificationBell, { global: { plugins: [i18n] } }), auth };
}

beforeEach(() => {
  api.listNotifications.mockReset().mockResolvedValue({ data: { items: [], unread_count: 0 } });
  api.getStreamToken.mockReset();
  sse.start.mockReset();
  sse.stop.mockReset();
});

describe('NotificationBell', () => {
  it('loads and listens for someone signed in', async () => {
    mountBell({ requires_2fa: false });
    await flushPromises();
    expect(api.listNotifications).toHaveBeenCalledTimes(1);
    expect(sse.start).toHaveBeenCalledTimes(1);
  });

  it('asks for nothing while the person must still enrol in two-factor, and starts once they have', async () => {
    const { auth } = mountBell({ requires_2fa: true });
    await flushPromises();
    expect(api.listNotifications).not.toHaveBeenCalled();
    expect(sse.start).not.toHaveBeenCalled();

    auth.user = { ...auth.user, requires_2fa: false } as MeResponse;
    await flushPromises();
    expect(api.listNotifications).toHaveBeenCalledTimes(1);
    expect(sse.start).toHaveBeenCalledTimes(1);
  });
});

describe('NotificationBell - following a notification', () => {
  function notif(link_url: string | null) {
    return {
      id: 7,
      category: 'share_created',
      payload: { sender_name: 'Ann', file_count: 1 },
      link_url,
      created_at: '2026-12-01T10:00:00',
      read_at: null,
    };
  }

  async function clickItem(link_url: string | null) {
    push.mockReset();
    api.deleteNotification.mockReset().mockResolvedValue({ data: { ok: true, unread_count: 0 } });
    api.listNotifications.mockResolvedValue({ data: { items: [notif(link_url)], unread_count: 1 } });
    const { w } = mountBell({ requires_2fa: false });
    await flushPromises();
    await w.find('.bell-trigger').trigger('click');
    await w.find('.notif-row').trigger('click');
    await flushPromises();
  }

  it('follows a link built on another origin (site.url) by its path, then dismisses it', async () => {
    await clickItem('https://files.example.test/share/abc?x=1#f');
    expect(push).toHaveBeenCalledWith('/share/abc?x=1#f');
    expect(api.deleteNotification).toHaveBeenCalledWith(7);
  });

  it.each(['javascript:alert(1)', '//evil.example/share/abc', 'not a url'])(
    'neither follows nor dismisses a link it refuses (%s)',
    async (link) => {
      await clickItem(link);
      expect(push).not.toHaveBeenCalled();
      expect(api.deleteNotification).not.toHaveBeenCalled();
    },
  );
});
