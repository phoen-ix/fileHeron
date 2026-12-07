/* Hash links (the Overview's setting search and "Recently changed",
 * `…/sign-in#tunable-<key>`, `…/system#auto-update`) name an element that
 * usually does not exist when the navigation settles: it renders once the
 * page's GET answers, and on Status & updates the async cards render ABOVE a
 * static target and push it down. vue-router scrolls once and skips a missing
 * element, so the page stayed at the top (audit 2026-12, F3-06).
 *
 * So the scroll is repeated while the page is still being built: on every DOM
 * change for FOLLOW_MS, until the user scrolls, clicks or types, or the next
 * navigation. */

/** Clear of the sticky app header. */
const HEADER_OFFSET_PX = 80;
const FOLLOW_MS = 5000;
const USER_INTENT = ['wheel', 'touchstart', 'keydown', 'mousedown'] as const;

let stopFollowing: (() => void) | null = null;

/** Called from the router's scrollBehavior on EVERY navigation: one without a
 *  hash ends the previous page's follow. */
export function scrollToHash(hash: string): void {
  stopFollowing?.();
  if (!hash) return;
  const id = hash.slice(1);

  const place = () => {
    const el = document.getElementById(id);
    if (!el) return;
    const top =
      el.getBoundingClientRect().top - document.documentElement.getBoundingClientRect().top - HEADER_OFFSET_PX;
    if (Math.abs(window.scrollY - top) > 1) window.scrollTo({ top, left: 0 });
  };

  const observer = new MutationObserver(place);
  const timer = setTimeout(end, FOLLOW_MS);
  function end() {
    observer.disconnect();
    clearTimeout(timer);
    for (const type of USER_INTENT) window.removeEventListener(type, end, true);
    if (stopFollowing === end) stopFollowing = null;
  }
  observer.observe(document.body, { childList: true, subtree: true });
  for (const type of USER_INTENT) window.addEventListener(type, end, { capture: true, passive: true });
  stopFollowing = end;
  place();
}
