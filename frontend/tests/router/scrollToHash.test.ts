/* A setting-search hit names an element the page renders only once its GET
 * answers (`#tunable-<key>`), or one that async cards then push down
 * (`#auto-update`). vue-router scrolled once, skipped the missing element, and
 * the page stayed at the top (audit 2026-12, F3-06). */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { RouteLocationNormalized } from 'vue-router';

import router from '@/router';

const to = (hash: string) => ({ hash }) as RouteLocationNormalized;

/** What the router does when a navigation settles. */
async function settle(hash: string) {
  // eslint-disable-next-line @typescript-eslint/no-deprecated -- vue-router's own successor API is experimental; router/index.ts still configures this hook
  const behavior = router.options.scrollBehavior;
  if (!behavior) throw new Error('the router has no scrollBehavior');
  await behavior(to(hash), to(''), null);
}

let scrollTo: ReturnType<typeof vi.fn>;

/** Mount the target `top` px down the page, as a GET answering would. */
function render(id: string, top: number) {
  const el = document.createElement('div');
  el.id = id;
  el.getBoundingClientRect = () => ({ top }) as DOMRect;
  document.body.appendChild(el);
  return el;
}

/** MutationObserver callbacks run as a microtask. */
const mutationsDelivered = () =>
  new Promise((r) => {
    setTimeout(r, 0);
  });

beforeEach(() => {
  scrollTo = vi.fn();
  window.scrollTo = scrollTo as unknown as typeof window.scrollTo;
  document.body.innerHTML = '';
});

afterEach(async () => {
  await settle('');
});

describe('hash navigation', () => {
  it('scrolls to a target that renders after the navigation settled', async () => {
    await settle('#tunable-rate_limit.lockout_threshold');
    await mutationsDelivered();
    expect(scrollTo).not.toHaveBeenCalled();

    render('tunable-rate_limit.lockout_threshold', 900);
    await mutationsDelivered();
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 820, left: 0 });
  });

  it('follows the target when content renders above it', async () => {
    const target = render('auto-update', 300);
    await settle('#auto-update');
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 220, left: 0 });

    target.getBoundingClientRect = () => ({ top: 1200 }) as DOMRect;
    document.body.prepend(document.createElement('section'));
    await mutationsDelivered();
    expect(scrollTo).toHaveBeenLastCalledWith({ top: 1120, left: 0 });
  });

  it('lets go once the user scrolls', async () => {
    await settle('#motd');
    window.dispatchEvent(new Event('wheel'));
    render('motd', 500);
    await mutationsDelivered();
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it('lets go after a few seconds', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    await settle('#motd');
    vi.advanceTimersByTime(5000);
    vi.useRealTimers();
    render('motd', 500);
    await mutationsDelivered();
    expect(scrollTo).not.toHaveBeenCalled();
  });

  it('a navigation without a hash ends the previous follow', async () => {
    await settle('#motd');
    await settle('');
    render('motd', 500);
    await mutationsDelivered();
    expect(scrollTo).not.toHaveBeenCalled();
  });
});
