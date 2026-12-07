/* Pinia store for the bell. Holds the most recent N notifications,
 * the unread count, and the SSE connection state. The connection
 * itself is owned by AppHeader which calls start/stop on auth changes. */
import { defineStore } from 'pinia';
import { computed, ref } from 'vue';

import { asEnvelope } from '@/api/client';
import {
  deleteAllNotifications as apiDeleteAll,
  deleteNotification as apiDeleteOne,
  listNotifications,
} from '@/api/notifications';
import type { NotificationItem } from '@/types/api';

const RECENT_LIMIT = 20;

export const useNotificationsStore = defineStore('notifications', () => {
  const items = ref<NotificationItem[]>([]);
  const unreadCount = ref(0);
  const connected = ref(false);
  const loading = ref(false);

  const hasUnread = computed(() => unreadCount.value > 0);

  async function refresh() {
    loading.value = true;
    try {
      // The bell is an UNREAD inbox: once a notification is read it drops off
      // on the next load (and the backend hard-deletes it after the retention
      // window). Fetch unread-only so read items never reappear on refresh.
      const { data } = await listNotifications({ unread: true, page_size: RECENT_LIMIT });
      items.value = data.items;
      unreadCount.value = data.unread_count;
    } catch {
      // Every caller is `void store.refresh()`, so a rejection here was an
      // uncaught error in the page. A load that fails keeps what the bell
      // shows; the stream and the next refresh bring it up to date.
    } finally {
      loading.value = false;
    }
  }

  function pushFromSSE(item: NotificationItem) {
    // Drop duplicates (same id) - SSE may deliver an item the list already has
    // during a race with the initial fetch. Only bump the unread badge when the
    // id is genuinely new, or a re-delivered item (already counted by refresh())
    // inflates the count.
    const existed = items.value.some((i) => i.id === item.id);
    items.value = items.value.filter((i) => i.id !== item.id);
    items.value.unshift(item);
    if (items.value.length > RECENT_LIMIT) items.value.length = RECENT_LIMIT;
    if (!existed && !item.read_at) unreadCount.value += 1;
  }

  async function remove(id: number) {
    const target = items.value.find((i) => i.id === id);
    if (!target) return;
    const lowered = unreadCount.value > 0 ? 1 : 0;
    // Delete → drop it from the bell immediately (optimistic).
    items.value = items.value.filter((i) => i.id !== id);
    unreadCount.value -= lowered;
    try {
      const { data } = await apiDeleteOne(id);
      unreadCount.value = data.unread_count;
    } catch (err) {
      // Already gone on the server - dismissed in another tab or device, or
      // aged out - so it stays gone here; the list and count are re-read, as
      // the stream never reports deletions. Putting it back made every click
      // on it bring it and the badge back.
      if (asEnvelope(err)?.code === 'NOTIFICATION_NOT_FOUND') {
        void refresh();
        return;
      }
      // Otherwise put back only this one. Restoring the whole list as it was
      // before the request dropped anything the stream pushed meanwhile.
      if (!items.value.some((i) => i.id === id)) {
        items.value = [...items.value, target].sort((a, b) => b.id - a.id);
      }
      unreadCount.value += lowered;
    }
  }

  async function removeAll() {
    const before = unreadCount.value;
    const snapshot = items.value;
    items.value = [];
    unreadCount.value = 0;
    try {
      await apiDeleteAll();
    } catch {
      items.value = snapshot;
      unreadCount.value = before;
    }
  }

  function reset() {
    items.value = [];
    unreadCount.value = 0;
    connected.value = false;
  }

  return {
    items,
    unreadCount,
    connected,
    loading,
    hasUnread,
    refresh,
    pushFromSSE,
    remove,
    removeAll,
    reset,
  };
});
