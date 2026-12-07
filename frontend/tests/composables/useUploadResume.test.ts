/* Which upload does a resumable file carry on with? Real Uppy, @uppy/tus and
 * tus-js-client, over a stand-in tusd (XMLHttpRequest), so the answer is the
 * libraries' own and not a mock's.
 *
 * tus-js-client kept a failed upload's URL in localStorage under a fingerprint
 * of the file (name, type, size, mtime) - not of the server's file row. A file
 * dropped again, after a Remove, a reload or on a new share, got a NEW row from
 * /api/uploads/init and then resumed the OLD upload: its bytes completed the
 * earlier row (in whatever share that was), and the new row never received one.
 * Only a Retry of the same row may carry on.
 *
 * And a failed upload that is dropped instead - Remove, or the add-files
 * Cancel / "Create another" (reset) - is ended on the server: @uppy/tus forgot
 * it when it failed, so nothing was sent, and its row stayed 'uploading',
 * holding back the share's announcement until the stale sweep. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { defineComponent, h, ref } from 'vue';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const initUpload = vi.hoisted(() => vi.fn());
vi.mock('@/api/uploads', () => ({ directUpload: vi.fn(), initUpload }));
const deleteFile = vi.hoisted(() => vi.fn());
vi.mock('@/api/files', () => ({ deleteFile }));

import { useUpload } from '@/composables/useUpload';
import { useSiteStore } from '@/stores/site';

// --- a stand-in tusd -------------------------------------------------------
interface Seen {
  method: string;
  path: string;
  envelope: string;
}
let seen: Seen[] = [];
let stored = new Map<string, { length: number; offset: number }>();
let created = 0;
let refuseNextChunk = false;
let refuseCreate = false;

function tusd(
  method: string,
  path: string,
  headers: Partial<Record<string, string[]>>,
): { status: number; headers: Record<string, string>; sent?: number } {
  const id = path.split('/uploads/')[1];
  if (method === 'POST') {
    // The pre-create hook refusing it (a full quota, say): no upload exists.
    if (refuseCreate) return { status: 403, headers: {} };
    const made = String(++created);
    stored.set(made, { length: Number(headers['Upload-Length']?.[0]), offset: 0 });
    return { status: 201, headers: { Location: `/uploads/${made}` } };
  }
  const upload = stored.get(id);
  if (!upload) return { status: 404, headers: {} };
  if (method === 'DELETE') {
    // tusd answers any request without the protocol version 412.
    if (headers['Tus-Resumable']?.[0] !== '1.0.0') return { status: 412, headers: {} };
    stored.delete(id);
    return { status: 204, headers: {} };
  }
  if (method === 'HEAD') {
    return { status: 200, headers: { 'Upload-Offset': String(upload.offset), 'Upload-Length': String(upload.length) } };
  }
  if (refuseNextChunk) {
    // Some bytes go out, then the chunk fails. A 4xx is not retried by tus, so
    // the attempt ends here, as a dropped connection does after its retries.
    refuseNextChunk = false;
    return { status: 400, headers: {}, sent: 4 };
  }
  upload.offset = upload.length;
  return { status: 204, headers: { 'Upload-Offset': String(upload.length) } };
}

class FakeXHR {
  status = 0;
  readyState = 0;
  responseText = '';
  withCredentials = false;
  upload: { onprogress: ((e: { lengthComputable: boolean; loaded: number }) => void) | null } = { onprogress: null };
  onload: (() => void) | null = null;
  onerror: ((e: unknown) => void) | null = null;
  private method = '';
  private path = '';
  private sentHeaders: Partial<Record<string, string[]>> = {};
  private reply: Record<string, string> = {};
  open(method: string, url: string) {
    this.method = method;
    this.path = url.replace(/^https?:\/\/[^/]+/, '');
    this.readyState = 1;
  }
  setRequestHeader(name: string, value: string) {
    (this.sentHeaders[name] ??= []).push(value);
  }
  getResponseHeader(name: string) {
    return this.reply[name] ?? null;
  }
  abort() {
    /* nothing in flight */
  }
  send() {
    // The envelope the SPA sets is the first Upload-Metadata value; tus adds
    // its own encoded copy of the Uppy meta after it.
    const envelope = this.sentHeaders['Upload-Metadata']?.[0] ?? '';
    seen.push({ method: this.method, path: this.path, envelope });
    const answer = tusd(this.method, this.path, this.sentHeaders);
    queueMicrotask(() => {
      if (answer.sent) this.upload.onprogress?.({ lengthComputable: true, loaded: answer.sent });
      this.status = answer.status;
      this.reply = answer.headers;
      this.readyState = 4;
      this.onload?.();
    });
  }
}

// The SPA ends an upload with a plain DELETE, as tus-js-client's own terminate does.
function tusdFetch(url: string, init: RequestInit = {}) {
  const method = init.method ?? 'GET';
  const path = url.replace(/^https?:\/\/[^/]+/, '');
  const version = new Headers(init.headers).get('Tus-Resumable');
  seen.push({ method, path, envelope: '' });
  const answer = tusd(method, path, { 'Tus-Resumable': version ? [version] : [] });
  return Promise.resolve(new Response(null, { status: answer.status }));
}

// --- the page ------------------------------------------------------------------
const FILE = new File([new Uint8Array(10)], 'big.bin', { type: 'application/octet-stream', lastModified: 1 });

function row(id: string) {
  return { data: { file_id: `row-${id}`, upload_metadata_header: `envelope-${id}`, tus_endpoint: '/uploads/' } };
}

function openPage() {
  let u!: ReturnType<typeof useUpload>;
  const page = mount(
    defineComponent({
      setup() {
        u = useUpload(ref('share-1'));
        return () => h('div');
      },
    }),
  );
  return { u, page };
}

async function failedUpload(u: ReturnType<typeof useUpload>) {
  u.add([FILE]);
  refuseNextChunk = true;
  await u.start();
  await flushPromises();
  const item = u.items.value[u.items.value.length - 1];
  expect(item.state).toBe('error');
  expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual(['POST /uploads/', 'PATCH /uploads/1']);
  seen = [];
  return item;
}

beforeEach(() => {
  setActivePinia(createPinia());
  useSiteStore().maxDirectUploadBytes = 1; // every file takes the resumable path
  localStorage.clear();
  seen = [];
  stored = new Map();
  created = 0;
  refuseNextChunk = false;
  refuseCreate = false;
  vi.stubGlobal('XMLHttpRequest', FakeXHR);
  vi.stubGlobal('fetch', tusdFetch);
  initUpload.mockReset().mockResolvedValueOnce(row('A')).mockResolvedValueOnce(row('B'));
  deleteFile.mockReset().mockResolvedValue({});
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('useUpload - which upload a file carries on with', () => {
  it('a file dropped again after its upload failed sends its bytes to its own new row', async () => {
    const { u, page } = openPage();
    const first = await failedUpload(u);
    u.remove(first.uid); // ends row A's upload (below)

    u.add([FILE]);
    await u.start();
    await flushPromises();

    const again = u.items.value[0];
    expect(again.fileId).toBe('row-B');
    expect(again.state).toBe('finalizing');
    expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual([
      'DELETE /uploads/1',
      'POST /uploads/',
      'PATCH /uploads/2',
    ]);
    expect(seen[1].envelope).toBe('envelope-B');
    expect(stored.get('2')?.offset).toBe(10);
    page.unmount();
  });

  it('after a reload the same file starts afresh instead of completing the old row', async () => {
    const before = openPage();
    await failedUpload(before.u);
    before.page.unmount();

    const after = openPage();
    after.u.add([FILE]);
    await after.u.start();
    await flushPromises();

    expect(after.u.items.value[0].fileId).toBe('row-B');
    expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual(['POST /uploads/', 'PATCH /uploads/2']);
    expect(seen[0].envelope).toBe('envelope-B');
    after.page.unmount();
  });

  it('a Retry carries on with the upload its own row started', async () => {
    const { u, page } = openPage();
    const item = await failedUpload(u);

    await u.retry(item.uid);
    await flushPromises();

    expect(initUpload).toHaveBeenCalledTimes(1);
    expect(item.fileId).toBe('row-A');
    expect(item.state).toBe('finalizing');
    expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual(['HEAD /uploads/1', 'PATCH /uploads/1']);
    expect(seen.every((r) => r.envelope === 'envelope-A')).toBe(true);
    expect(stored.get('1')?.offset).toBe(10);
    page.unmount();
  });
});

describe('useUpload - a failed upload that is dropped is ended', () => {
  type Upload = ReturnType<typeof useUpload>;

  // tusd's post-terminate hook then deletes the row and releases its quota.
  it.each([
    [
      'Remove',
      (u: Upload, uid: string) => {
        u.remove(uid);
      },
    ],
    [
      'Cancel or "Create another"',
      (u: Upload) => {
        u.reset();
      },
    ],
  ])('%s ends its upload on the server', async (_how, drop) => {
    const { u, page } = openPage();
    const item = await failedUpload(u);

    drop(u, item.uid);
    await flushPromises();

    expect(seen.map((r) => `${r.method} ${r.path}`)).toEqual(['DELETE /uploads/1']);
    expect(stored.has('1')).toBe(false);
    expect(deleteFile).not.toHaveBeenCalled();
    page.unmount();
  });

  it('a row whose upload tusd never created is deleted through the API', async () => {
    const { u, page } = openPage();
    u.add([FILE]);
    refuseCreate = true;
    await u.start();
    await flushPromises();
    const item = u.items.value[0];
    expect(item.state).toBe('error');
    expect(item.fileId).toBe('row-A');
    seen = [];

    u.remove(item.uid);
    await flushPromises();

    expect(deleteFile).toHaveBeenCalledWith('row-A');
    expect(seen).toEqual([]);
    page.unmount();
  });

  it('an upload that went through is never ended', async () => {
    const { u, page } = openPage();
    u.add([FILE]);
    await u.start();
    await flushPromises();
    expect(u.items.value[0].state).toBe('finalizing');
    seen = [];

    u.reset();
    await flushPromises();

    expect(seen).toEqual([]);
    expect(stored.get('1')?.offset).toBe(10);
    expect(deleteFile).not.toHaveBeenCalled();
    page.unmount();
  });
});
