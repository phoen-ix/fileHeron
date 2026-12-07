/* stop() landing while the stream token was being minted (a logout, an
 * unmount) was ignored after the await: the EventSource opened anyway, with
 * nothing left to close it, delivering the previous user's events for ~60 s. */
import { defineComponent, h } from 'vue';
import { flushPromises, mount } from '@vue/test-utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { useSSE } from '@/composables/useSSE';

describe('useSSE', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('does not open a stream after stop() ran during the token mint', async () => {
    const opened = vi.fn();
    vi.stubGlobal(
      'EventSource',
      class {
        constructor(url: string) {
          opened(url);
        }
        close() {}
      },
    );
    let release!: (u: string) => void;
    let sse!: ReturnType<typeof useSSE>;
    mount(
      defineComponent({
        setup() {
          sse = useSSE({
            url: () => new Promise<string>((res) => (release = res)),
            onMessage: () => {},
          });
          return () => h('div');
        },
      }),
    );
    sse.start(); // fires the connect without awaiting it
    sse.stop();
    release('/api/notifications/stream?token=t');
    await flushPromises(); // let the connect continuation run to the end
    expect(opened).not.toHaveBeenCalled();
  });

  // An EventSource hands a frame with an `event:` line only to listeners of
  // that name, never to onmessage. The admin stream names every frame
  // `cron_run`, so the System and Scheduled tasks pages never heard one.
  it('hands the named frames it was asked for to onMessage', async () => {
    const streams: EventTarget[] = [];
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
    const got: [string, string][] = [];
    let sse!: ReturnType<typeof useSSE>;
    mount(
      defineComponent({
        setup() {
          sse = useSSE({
            url: '/api/admin/system/stream?token=t',
            events: ['cron_run'],
            onMessage: (e) => got.push([e.type, String(e.data)]),
          });
          return () => h('div');
        },
      }),
    );
    sse.start();
    await flushPromises();

    const [stream] = streams;
    stream.dispatchEvent(new MessageEvent('cron_run', { data: '{"job_name":"expire_files"}', lastEventId: '7' }));
    stream.dispatchEvent(new MessageEvent('something_else', { data: 'x' }));

    expect(got).toEqual([['cron_run', '{"job_name":"expire_files"}']]);
    expect(sse.lastEventId.value).toBe('7');
  });
});
