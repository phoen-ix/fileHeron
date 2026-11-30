/* Tests the queue-management surface of useUpload. The actual upload
 * paths (direct + TUS) hit fetch / Uppy and are exercised in the
 * Phase 3a/3b backend smoke tests, not here. */
import { defineComponent, h, ref, type Ref } from 'vue';
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// `useUpload` reads the LIVE direct-upload ceiling from the site store rather
// than a build-time constant (audit #2), so these need a Pinia.
beforeEach(() => {
  setActivePinia(createPinia());
  uploads.directUpload.mockReset();
  uploads.initUpload.mockReset();
});

// Stub Uppy's plugin chain - the composable's add/remove/retry
// branches don't call into Uppy until start(), and we never call
// start() here.
vi.mock('@uppy/tus', () => ({ default: class {} }));
vi.mock('@uppy/core', () => {
  return {
    default: class FakeUppy {
      use() {
        return this;
      }
      on() {
        return this;
      }
      addFile() {
        return 'fake-id';
      }
      removeFile() {
        /* noop */
      }
      getFile() {
        return null;
      }
      getFiles() {
        return [];
      }
      cancelAll() {
        /* noop */
      }
      upload() {
        return Promise.resolve();
      }
    },
  };
});

// The upload API itself: nothing here may reach the network (a real request
// goes to happy-dom's localhost:3000 and fails - tests/setup/noRealNetwork.ts
// now fails any test that tries).
const uploads = vi.hoisted(() => ({ directUpload: vi.fn(), initUpload: vi.fn() }));
vi.mock('@/api/uploads', () => uploads);

import { useUpload } from '@/composables/useUpload';

function fakeFile(name: string, size: number): File {
  return new File([new Uint8Array(size)], name, { type: 'text/plain' });
}

// useUpload calls onBeforeUnmount internally to cancel in-flight
// Uppy uploads on teardown. Vue requires lifecycle hooks be
// registered during a component's setup() - calling the composable
// bare emits a "no active component instance" warning. Mounting it
// inside a tiny host binds the hook to a real lifecycle.
function makeHost(shareId: Ref<string | null>) {
  return defineComponent({
    setup() {
      const u = useUpload(shareId);
      return { u };
    },
    render() {
      return h('div');
    },
  });
}

describe('useUpload', () => {
  it('add() enqueues files in queued state', () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    u.add([fakeFile('a.txt', 10), fakeFile('b.txt', 20)]);
    expect(u.items.value).toHaveLength(2);
    expect(u.items.value[0].state).toBe('queued');
    expect(u.items.value[0].progress).toBe(0);
    expect(u.items.value[1].file.name).toBe('b.txt');
    wrapper.unmount();
  });

  it('remove() removes by uid', () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    u.add([fakeFile('a.txt', 10), fakeFile('b.txt', 20)]);
    const targetUid = u.items.value[0].uid;
    u.remove(targetUid);
    expect(u.items.value).toHaveLength(1);
    expect(u.items.value[0].file.name).toBe('b.txt');
    wrapper.unmount();
  });

  it('retry() resets state to queued', async () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    u.add([fakeFile('a.txt', 10)]);
    const item = u.items.value[0];
    item.state = 'error';
    item.error = 'simulated';
    item.progress = 42;
    // The retried upload fails again - through the mocked API, not a network.
    uploads.directUpload.mockRejectedValueOnce(new Error('offline'));
    const promise = u.retry(item.uid);
    // The previous error is cleared synchronously, before the new attempt runs.
    expect(item.error).toBeNull();
    expect(item.progress).toBe(0);
    await promise;
    expect(uploads.directUpload).toHaveBeenCalledTimes(1);
    expect(item.state).toBe('error');
    expect(item.error).toBe('offline');
    expect(item.errorCode).toBe('UPLOAD_FAILED');
    wrapper.unmount();
  });

  it('totalBytes / uploadedBytes reflect the queue', () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    u.add([fakeFile('a.txt', 100), fakeFile('b.txt', 250)]);
    expect(u.totalBytes.value).toBe(350);
    expect(u.uploadedBytes.value).toBe(0);
    u.items.value[0].bytesUploaded = 50;
    expect(u.uploadedBytes.value).toBe(50);
    wrapper.unmount();
  });

  it('isActive is false for an empty queue', () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    expect(u.isActive.value).toBe(false);
    wrapper.unmount();
  });

  it('add() appends a queued log entry per file', () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    u.add([fakeFile('a.txt', 10), fakeFile('b.txt', 20)]);
    expect(u.log.value).toHaveLength(2);
    expect(u.log.value[0].kind).toBe('queued');
    expect(u.log.value[0].fileName).toBe('a.txt');
    expect(u.log.value[0].uid).toBe(u.items.value[0].uid);
    expect(u.log.value[0].messageKey).toBe('share_create.progress.log.queued');
    expect(typeof u.log.value[0].ts).toBe('number');
    wrapper.unmount();
  });

  it('reset() clears items and log', () => {
    const shareId = ref<string | null>('share-uuid');
    const wrapper = mount(makeHost(shareId));
    const u = wrapper.vm.u;
    u.add([fakeFile('a.txt', 10), fakeFile('b.txt', 20)]);
    expect(u.items.value).toHaveLength(2);
    expect(u.log.value.length).toBeGreaterThan(0);
    u.reset();
    expect(u.items.value).toHaveLength(0);
    expect(u.log.value).toHaveLength(0);
    wrapper.unmount();
  });
});
