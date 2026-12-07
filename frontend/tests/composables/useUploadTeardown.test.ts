/* Leaving a share page must let its Uppy instance go. @uppy/core puts an
 * 'online' and an 'offline' listener on window in its constructor and takes
 * them off only in destroy(); the composable called cancelAll() on unmount, so
 * every ShareCreate / ShareDetail visit kept one Uppy + Tus instance - and the
 * closures over its items - alive for the tab's life (audit 2026-12, F2-23).
 * The real @uppy/core here, not the FakeUppy the other upload tests use. */
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h, ref } from 'vue';

import { useUpload } from '@/composables/useUpload';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('useUpload teardown', () => {
  it('takes the window listeners its Uppy added off again on unmount', () => {
    setActivePinia(createPinia());
    const added = vi.spyOn(window, 'addEventListener');
    const removed = vi.spyOn(window, 'removeEventListener');
    const Host = defineComponent({
      setup() {
        useUpload(ref('share-uuid'));
        return () => h('div');
      },
    });
    const w = mount(Host);
    const online = added.mock.calls.filter(([type]) => type === 'online' || type === 'offline');
    expect(online).toHaveLength(2);

    w.unmount();
    for (const [type, listener] of online) {
      expect(removed).toHaveBeenCalledWith(type, listener);
    }
  });
});
