/* Notifications store - push / remove / removeAll behaviour. The HTTP + SSE
 * plumbing is mocked so we test only the local state transitions the bell
 * relies on. The bell is a delete-to-dismiss inbox (no read/unread). */
import { setActivePinia, createPinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { useNotificationsStore } from '@/stores/notifications';
import type { NotificationItem } from '@/types/api';

vi.mock('@/api/notifications', () => ({
  listNotifications: vi.fn(async () => ({
    data: { items: [], unread_count: 0, page: 1, page_size: 20, total: 0 },
  })),
  deleteNotification: vi.fn(async () => ({ data: { ok: true, unread_count: 0 } })),
  deleteAllNotifications: vi.fn(async () => ({ data: { ok: true, unread_count: 0 } })),
}));

beforeEach(() => {
  setActivePinia(createPinia());
  // The api mocks are module-level vi.fn()s; without clearing, a delete call
  // from one test leaks into the next test's call-count assertions.
  vi.clearAllMocks();
});

function fakeNotif(id: number): any {
  return {
    id,
    category: 'share_created',
    payload: { sender_name: 'Alice', file_count: 1 },
    link_url: '/share/abc',
    created_at: new Date().toISOString(),
    read_at: null,
  };
}

const typedNotif = (id: number) => fakeNotif(id) as NotificationItem;

describe('notifications store', () => {
  it('pushFromSSE prepends and bumps the count', () => {
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    s.pushFromSSE(fakeNotif(2));
    expect(s.items.length).toBe(2);
    expect(s.items[0].id).toBe(2);
    expect(s.unreadCount).toBe(2);
  });

  it('pushFromSSE deduplicates by id', () => {
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    s.pushFromSSE(fakeNotif(1));
    expect(s.items.length).toBe(1);
    expect(s.unreadCount).toBe(1); // duplicate id must NOT re-count
  });

  it('remove deletes the item from the bell + lowers the count', async () => {
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    s.pushFromSSE(fakeNotif(2));
    expect(s.unreadCount).toBe(2);
    await s.remove(1);
    expect(s.items.find((i) => i.id === 1)).toBeUndefined();
    expect(s.items.length).toBe(1);
    expect(s.unreadCount).toBe(0); // mock returns 0
  });

  it('remove keeps an item the server already deleted gone, and re-reads the bell', async () => {
    const api = vi.mocked(await import('@/api/notifications'));
    api.deleteNotification.mockRejectedValueOnce({
      isAxiosError: true,
      response: { status: 404, data: { code: 'NOTIFICATION_NOT_FOUND', error: 'gone' } },
    });
    const s = useNotificationsStore();
    s.pushFromSSE(typedNotif(1));
    s.pushFromSSE(typedNotif(2));
    await s.remove(1);
    await new Promise((r) => setTimeout(r, 0));
    expect(s.items.find((i) => i.id === 1)).toBeUndefined();
    expect(api.listNotifications).toHaveBeenCalledTimes(1);
  });

  it('a failed remove puts back only that item, keeping one pushed meanwhile', async () => {
    const api = vi.mocked(await import('@/api/notifications'));
    const s = useNotificationsStore();
    s.pushFromSSE(typedNotif(1));
    let fail: (e: unknown) => void = () => undefined;
    api.deleteNotification.mockReturnValueOnce(
      new Promise<never>((_r, rej) => {
        fail = rej;
      }),
    );
    const pending = s.remove(1);
    s.pushFromSSE(typedNotif(2));
    fail({ isAxiosError: true, response: { status: 500, data: { code: 'INTERNAL_ERROR', error: 'x' } } });
    await pending;
    expect(s.items.map((i) => i.id)).toEqual([2, 1]);
    expect(s.unreadCount).toBe(2);
  });

  it('remove is a no-op for an unknown id', async () => {
    const api: any = await import('@/api/notifications');
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    await s.remove(999);
    expect(s.items.length).toBe(1);
    expect(api.deleteNotification).not.toHaveBeenCalled();
  });

  // Delete-to-dismiss: every notification the user still has, with no
  // `unread` filter - nothing has set read_at since v1.6.1 (audit 2026-12, B8-09).
  it('refresh fetches the whole bell', async () => {
    const api: any = await import('@/api/notifications');
    const s = useNotificationsStore();
    await s.refresh();
    expect(api.listNotifications).toHaveBeenCalledWith({ page_size: 20 });
  });

  it('counts a pushed notification whatever its read_at says', () => {
    const s = useNotificationsStore();
    s.pushFromSSE({ ...typedNotif(1), read_at: '2026-01-01T00:00:00' });
    expect(s.unreadCount).toBe(1);
  });

  // `refresh` had a `finally` and no `catch`, and every caller is `void
  // store.refresh()`: a refused or failed load was an uncaught error in the
  // page. Someone who must still enrol in two-factor got one on every page,
  // because the list is closed to them until they have (2026-11-21).
  it('a refresh that fails keeps what the bell shows and raises nothing', async () => {
    const api = await import('@/api/notifications');
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    vi.mocked(api.listNotifications).mockRejectedValueOnce(
      Object.assign(new Error('Request failed with status code 403'), { isAxiosError: true }),
    );

    await expect(s.refresh()).resolves.toBeUndefined();

    expect(s.items.map((i) => i.id)).toEqual([1]);
    expect(s.unreadCount).toBe(1);
  });

  it('removeAll empties the bell', async () => {
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    s.pushFromSSE(fakeNotif(2));
    s.pushFromSSE(fakeNotif(3));
    await s.removeAll();
    expect(s.unreadCount).toBe(0);
    expect(s.items).toEqual([]);
  });

  it('reset clears state', () => {
    const s = useNotificationsStore();
    s.pushFromSSE(fakeNotif(1));
    s.reset();
    expect(s.items).toEqual([]);
    expect(s.unreadCount).toBe(0);
  });
});
