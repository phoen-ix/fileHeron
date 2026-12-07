/* A list or chart that refetches on a new selection shows the answer for the
 * selection made LAST, whichever request finishes last. The webhook
 * deliveries panel and the analytics range kept the slower answer
 * (audit 2026-12, F3-05). */
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

type Answer = Promise<{ data: unknown }>;
const api = vi.hoisted(() => ({
  listWebhooks: vi.fn<() => Answer>(),
  getWebhookEvents: vi.fn<() => Answer>(),
  listWebhookDeliveries: vi.fn<(id: number) => Answer>(),
  getAnalytics: vi.fn<(days: number) => Answer>(),
}));
vi.mock('@/api/admin', () => ({
  ...api,
  exportAnalyticsCsv: vi.fn(),
  createWebhook: vi.fn(),
  deleteWebhook: vi.fn(),
  retryWebhookDelivery: vi.fn(),
  testWebhook: vi.fn(),
  updateWebhook: vi.fn(),
}));
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast: vi.fn(), confirm: vi.fn() }) }));

import AdminAnalytics from '@/views/AdminAnalytics.vue';
import AdminSettingsWebhooks from '@/views/AdminSettingsWebhooks.vue';

function mountIt(component: Parameters<typeof mount>[0]) {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(component, {
    global: { plugins: [i18n], stubs: { AdminPageHeader: { template: '<div><slot name="actions" /></div>' } } },
  });
}

/** A request the test answers by hand, in any order. */
function deferred() {
  let resolve: (v: { data: unknown }) => void = () => undefined;
  const promise = new Promise<{ data: unknown }>((r) => {
    resolve = r;
  });
  return {
    promise,
    resolve: (data: unknown) => {
      resolve({ data });
    },
  };
}

function button(scope: Pick<VueWrapper, 'findAll'>, text: string) {
  const found = scope.findAll('button').find((b) => b.text() === text);
  if (!found) throw new Error(`no button ${text}`);
  return found;
}

beforeEach(() => {
  Object.values(api).forEach((f) => {
    f.mockReset();
  });
});

describe('webhook deliveries panel', () => {
  const hook = (id: number, name: string) => ({
    id,
    name,
    url: `https://hooks.test/${String(id)}`,
    event_types: ['share.created'],
    active: true,
    secret_set: true,
    created_at: '2026-12-01T00:00:00',
  });
  const delivery = (id: number, event_type: string) => ({
    id,
    event_type,
    status: 'sent',
    response_code: 200,
    attempts: 1,
  });

  it('shows the open webhook its own deliveries when the other answer lands last', async () => {
    api.listWebhooks.mockResolvedValue({ data: [hook(1, 'alpha'), hook(2, 'beta')] });
    api.getWebhookEvents.mockResolvedValue({ data: { events: ['share.created'] } });
    const forAlpha = deferred();
    const forBeta = deferred();
    api.listWebhookDeliveries.mockImplementation((id) => (id === 1 ? forAlpha.promise : forBeta.promise));
    const w = mountIt(AdminSettingsWebhooks);
    await flushPromises();

    const [alpha, beta] = w.findAll('.hook');
    await button(alpha, en.admin_webhooks.deliveries).trigger('click');
    await button(beta, en.admin_webhooks.deliveries).trigger('click');
    forBeta.resolve([delivery(20, 'beta.event')]);
    await flushPromises();
    forAlpha.resolve([delivery(10, 'alpha.event')]);
    await flushPromises();

    const panel = w.findAll('.hook')[1].find('.deliveries');
    expect(panel.text()).toContain('beta.event');
    expect(panel.text()).not.toContain('alpha.event');
  });
});

describe('analytics range', () => {
  const body = (days: number, shares: number) => ({
    days,
    range: { from: '2026-11-01', to: '2026-12-01' },
    storage_trend: [],
    storage_as_of: null,
    shares_created: [{ date: '2026-12-01', count: shares }],
    downloads: [],
    av_quarantines: [],
    file_states: {},
    top_uploaders: [],
    top_shares: [],
    quota_warnings: [],
  });

  it('keeps the chosen range when the previous one answers last', async () => {
    const answers = new Map<number, ReturnType<typeof deferred>>();
    api.getAnalytics.mockImplementation((days) => {
      const d = deferred();
      answers.set(days, d);
      return d.promise;
    });
    const answer = (days: number, shares: number) => {
      const d = answers.get(days);
      if (!d) throw new Error(`no request for ${String(days)} days`);
      d.resolve(body(days, shares));
    };
    const w = mountIt(AdminAnalytics);
    const range = (n: number) => button(w, en.admin_analytics.range_days.replace('{n}', String(n)));
    answer(30, 3);
    await flushPromises();
    await range(7).trigger('click');
    await range(90).trigger('click');
    answer(90, 900);
    await flushPromises();
    answer(7, 7);
    await flushPromises();

    expect(w.text()).toContain('900');
    expect(w.find('.fh-notice').exists()).toBe(false);
  });
});
