/* The 404 page reports the path it could not match. Secret and secret-request
 * links carry their bearer token in the fragment (`/s#<token>`, `/r#<token>`),
 * and vue-router's fullPath includes it: a link opened under a path the router
 * does not match (a site URL saved with a path, a mangled link) stored the live
 * token in the error log. Only the path is sent - and a link rewriter that
 * percent-encoded the `#` leaves the token IN the path, so the path is cut
 * there too. A real router, so the path is the one the page is given. */
import { flushPromises, mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import { createMemoryHistory, createRouter } from 'vue-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const beacon = vi.hoisted(() => ({ report: vi.fn() }));
vi.mock('@/api/telemetry', () => ({ reportPage404: beacon.report }));

import NotFound from '@/views/NotFound.vue';

beforeEach(() => {
  beacon.report.mockReset().mockResolvedValue({});
});

describe('NotFound - the 404 beacon', () => {
  it.each([
    ['/files/s', '/files/s#tok-live-secret'],
    ['/files/r', '/files/r?x=1#tok-live-request'],
    ['/files/s', '/files/s%23tok-live-secret'],
    ['/files/r', '/files/r%23tok-live-request%23more'],
    ['/nope', '/nope'],
  ])('reports %s for %s', async (path, opened) => {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/:pathMatch(.*)*', component: { template: '<div />' } }],
    });
    await router.push(opened);
    await router.isReady();
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
    mount(NotFound, { global: { plugins: [router, i18n], stubs: { AuthCanvas: true } } });
    await flushPromises();

    expect(beacon.report).toHaveBeenCalledTimes(1);
    expect(beacon.report).toHaveBeenCalledWith(path);
    expect(beacon.report.mock.calls[0][0]).not.toContain('tok-');
  });
});
