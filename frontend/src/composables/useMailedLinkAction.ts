/* A page reached from a mailed link acts on a CLICK, never on load.
 *
 * Mail link scanners (Microsoft 365, Proofpoint, Mimecast) open every link in a
 * mail and render the page in a real browser, scripts and all - so whatever a
 * page does when it mounts, the scanner does for the recipient before they have
 * read the mail. On 2026-11-20 and again on 2026-11-26 one unsubscribed a user
 * within 80 seconds of the mail going out; the same scanner on the OLD address
 * of an email change would have cancelled it, and on the new one confirmed it.
 * A scanner follows links; it does not press buttons. Public downloads got the
 * same rule in v2.32.0 (`public_link.assert_download_ticket`).
 *
 * `backend/tests/test_frontend_mailed_links.py` keeps every page with a token
 * in its route from calling a mutating API when it mounts. */
import { ref, shallowRef } from 'vue';
import { useRoute } from 'vue-router';

import { useApiError } from '@/composables/useApiError';

export type MailedLinkState = 'ready' | 'working' | 'done' | 'error';

export function useMailedLinkAction<T>(run: (token: string) => Promise<T>) {
  const route = useRoute();
  const { describe } = useApiError();

  const state = ref<MailedLinkState>('ready');
  const error = ref<string | null>(null);
  const result = shallowRef<T | null>(null);

  async function act(): Promise<void> {
    if (state.value !== 'ready') return;
    state.value = 'working';
    try {
      result.value = await run(String(route.params.token ?? ''));
      state.value = 'done';
    } catch (e) {
      error.value = describe(e);
      state.value = 'error';
    }
  }

  return { state, error, result, act };
}
