import { mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import { describe, expect, it } from 'vitest';

import en from '@/i18n/locales/en.json';
import type { LogEntry, UploadItem } from '@/composables/useUpload';
import type { InlinePublicLinkResult } from '@/types/api';

import ShareUploadProgress from '@/components/ShareUploadProgress.vue';

function item(over: Partial<UploadItem> = {}): UploadItem {
  return {
    uid: 'u1',
    file: new File([new Uint8Array(10)], 'a.txt', { type: 'text/plain' }),
    state: 'uploading',
    progress: 40,
    fileId: null,
    error: null,
    errorCode: null,
    bytesUploaded: 4,
    relativeDir: null,
    ...over,
  };
}

function logEntry(over: Partial<LogEntry> = {}): LogEntry {
  return {
    id: 'l1',
    ts: 1_700_000_000_000,
    uid: 'u1',
    fileName: 'a.txt',
    kind: 'done',
    messageKey: 'share_create.progress.log.done',
    ...over,
  };
}

const PUBLIC_LINK: InlinePublicLinkResult = {
  id: 'pl1',
  url: 'https://example.com/d/tok',
  download_limit: null,
  downloads_remaining: null,
  notify_on_download: false,
  has_password: false,
  created_at: '2026-06-01T00:00:00Z',
};

function makeWrapper(props: Record<string, unknown>) {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(ShareUploadProgress, {
    global: { plugins: [i18n] },
    props: {
      items: [item()],
      publicLink: null,
      log: [],
      isActive: true,
      allDone: false,
      errorCount: 0,
      ...props,
    },
  });
}

describe('ShareUploadProgress', () => {
  it('shows the public-link box only when a link is present', () => {
    expect(makeWrapper({ publicLink: null }).find('.plaintext-box').exists()).toBe(false);
    const w = makeWrapper({ publicLink: PUBLIC_LINK });
    expect(w.find('.plaintext-box').exists()).toBe(true);
    expect(w.find('.plaintext-token').text()).toBe('https://example.com/d/tok');
  });

  it('says the link can be copied again later, never that it is shown once', () => {
    // The share page keeps showing the URL (the token is stored encrypted);
    // "copy it now, it won't be shown again" made users think it was lost.
    const box = makeWrapper({ publicLink: PUBLIC_LINK }).find('.plaintext-box').text();
    expect(box).toContain("copy it again any time from the share's page");
    expect(box).not.toMatch(/shown once|won't be shown again/i);
  });

  // A held share's page shows no link panel until it is approved, and the link
  // opens nothing before then: "copy it again any time" was not true.
  it("says a held share's link works, and can be copied again, once approved", () => {
    const box = makeWrapper({ publicLink: PUBLIC_LINK, pendingApproval: true }).find('.plaintext-box').text();
    expect(box).toContain(en.share_create.public_link.result_warning_pending);
    expect(box).toMatch(/once the share is approved/);
    expect(box).not.toContain('any time');
  });

  it('hides action buttons while active, shows them when settled', () => {
    expect(makeWrapper({ isActive: true }).find('.actions').exists()).toBe(false);
    expect(makeWrapper({ isActive: false }).find('.actions').exists()).toBe(true);
  });

  it('emits view-share and create-another from the action buttons', async () => {
    const w = makeWrapper({ isActive: false, allDone: true });
    await w.find('.actions .fh-btn').trigger('click');
    await w.find('.actions .fh-btn-text').trigger('click');
    expect(w.emitted('view-share')).toBeTruthy();
    expect(w.emitted('create-another')).toBeTruthy();
  });

  it('re-emits retry for a failed file', async () => {
    const w = makeWrapper({
      items: [item({ state: 'error', error: 'boom' })],
      isActive: false,
      errorCount: 1,
    });
    // UploadFileRow renders a Retry button for error rows; clicking it
    // bubbles a retry event with the uid.
    const retryBtn = w.findAll('button').find((b) => b.text() === en.upload.actions.retry);
    expect(retryBtn).toBeTruthy();
    await retryBtn!.trigger('click');
    expect(w.emitted('retry')).toEqual([['u1']]);
  });

  it('renders translated, timestamped log lines', () => {
    const w = makeWrapper({
      log: [logEntry({ kind: 'done', messageKey: 'share_create.progress.log.done' })],
    });
    const entry = w.find('.log-entry');
    expect(entry.exists()).toBe(true);
    expect(entry.attributes('data-kind')).toBe('done');
    expect(entry.text()).toContain('a.txt');
    expect(entry.text()).toContain('done');
  });

  it('shows the partial-failure header when settled with errors', () => {
    const w = makeWrapper({ isActive: false, errorCount: 2 });
    expect(w.find('.progress-title').text()).toBe('2 files failed');
  });
});

describe('ShareUploadProgress - a long log', () => {
  it('renders only the newest 200 lines and counts the rest', () => {
    const log = Array.from({ length: 1500 }, (_, i) =>
      logEntry({ id: `l${String(i)}`, fileName: `f${String(i)}.txt` }),
    );
    const w = makeWrapper({ log, isActive: true });
    const lines = w.findAll('.log-entry:not(.log-earlier)');
    expect(lines).toHaveLength(200);
    expect(lines[199].text()).toContain('f1499.txt');
    expect(lines[0].text()).toContain('f1300.txt');
    expect(w.find('[data-testid="log-earlier"]').text()).toBe('1300 earlier entries not shown');
  });

  it('shows no count while everything fits', () => {
    const w = makeWrapper({ log: [logEntry()] });
    expect(w.find('[data-testid="log-earlier"]').exists()).toBe(false);
  });
});

describe('ShareUploadProgress - nothing arrived', () => {
  it('offers to discard the empty share once settled', async () => {
    const w = makeWrapper({ isActive: false, errorCount: 1, nothingArrived: true });
    expect(w.find('[data-testid="nothing-arrived"]').text()).toBe(en.share_create.progress.nothing_arrived);
    await w.find('[data-testid="discard-empty-share"]').trigger('click');
    expect(w.emitted('discard')).toHaveLength(1);
  });

  it.each([
    ['while uploads still run', { isActive: true, nothingArrived: true }],
    ['when something arrived', { isActive: false, nothingArrived: false }],
  ])('offers nothing %s', (_when, props) => {
    const w = makeWrapper(props);
    expect(w.find('[data-testid="discard-empty-share"]').exists()).toBe(false);
    expect(w.find('[data-testid="nothing-arrived"]').exists()).toBe(false);
  });
});
