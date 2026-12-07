/* The System page re-reads its status when a scheduled task finishes. The
 * admin stream names those frames `cron_run`, which an EventSource hands only to
 * a listener of that name - so the page, listening for unnamed frames, never
 * refreshed. Mounted with the real useSSE over a stand-in EventSource. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({ status: vi.fn() }));
vi.mock('@/api/admin', () => ({
  applyRollback: vi.fn(),
  applyUpdate: vi.fn(),
  cancelPendingUpdate: vi.fn(),
  checkUpdatesNow: vi.fn(),
  forcePendingUpdate: vi.fn(),
  runLiveChecks: vi.fn(),
  getSystemStatus: api.status,
  getTransferActivity: vi.fn(() => Promise.resolve({ data: { uploads: 0, downloads: 0, pending_update: null } })),
  getUpdaterJob: vi.fn(),
  getUpdaterStatus: vi.fn(() => Promise.resolve({ data: { job_in_progress: null } })),
}));
vi.mock('@/api/notifications', () => ({ getStreamToken: vi.fn(() => Promise.resolve({ data: { token: 't' } })) }));
vi.mock('@/utils/staleBundle', () => ({ reloadAfterUpdate: vi.fn(), takeUpdateDoneNotice: () => null }));

import AdminSystem from '@/views/AdminSystem.vue';

let streams: EventTarget[] = [];

beforeEach(() => {
  setActivePinia(createPinia());
  streams = [];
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
  vi.useFakeTimers();
  api.status.mockReset().mockReturnValue(new Promise(() => undefined)); // the page body is not under test
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('AdminSystem - live status', () => {
  it('re-reads the status once a scheduled task finishes', async () => {
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
    const w = mount(AdminSystem, {
      global: {
        plugins: [i18n],
        stubs: {
          AdminPageHeader: { template: '<header><slot /></header>' },
          AutoUpdateSection: true,
          TunableFields: true,
          UpdatesSection: true,
          RouterLink: { template: '<a><slot /></a>' },
        },
      },
    });
    await flushPromises();
    expect(streams).toHaveLength(1);
    expect(api.status).toHaveBeenCalledTimes(1);

    for (const job of ['announce_ready_shares', 'drain_pending_update']) {
      streams[0].dispatchEvent(new MessageEvent('cron_run', { data: JSON.stringify({ job_name: job }) }));
    }
    await vi.advanceTimersByTimeAsync(500);

    expect(api.status).toHaveBeenCalledTimes(2);
    w.unmount();
  });
});
