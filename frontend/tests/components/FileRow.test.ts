/* A file row offers Download and Preview only when the server will hand the
 * viewer the bytes: the share page passes `noFetch` for a spent download
 * budget or an approver who may not open files (F2-14). */
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

import FileRow from '@/components/FileRow.vue';
import { useAuthStore } from '@/stores/auth';
import { useUiStore } from '@/stores/ui';
import type { MeResponse } from '@/types/api';

const FILE = {
  id: 'f1',
  original_filename: 'a.txt',
  mime_type: 'text/plain',
  size_bytes: 3,
  state: 'clean' as const,
  created_at: '2026-09-28T08:00:00',
  finalized_at: '2026-09-28T08:00:00',
  sha256_hex: null,
};

function buttons(noFetch?: boolean, file: typeof FILE & { av_unscanned?: boolean } = FILE) {
  setActivePinia(createPinia());
  useAuthStore().user = { id: 1, role: 'employee', file_preview_enabled: true } as MeResponse;
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(FileRow, { props: { file, noFetch }, global: { plugins: [i18n] } });
  return w.findAll('button').map((b) => b.text());
}

describe('FileRow', () => {
  it('offers Preview and Download by default', () => {
    expect(buttons()).toEqual([en.file_preview.open, en.files.actions.download]);
  });

  it("offers neither when the bytes are not the viewer's to fetch", () => {
    expect(buttons(true)).toEqual([]);
  });

  // The server refuses every preview of an av_unscanned file (409
  // FILE_NOT_SCANNED): the button could only ever answer with a toast.
  it('offers no Preview for a file clamd never read, only Download', () => {
    expect(buttons(false, { ...FILE, av_unscanned: true })).toEqual([en.files.actions.download]);
  });
});

/* Swapping a file meant "delete, then add" - and deleting the only file of a
 * share ended it, and its public link for good, with the plain "Delete this
 * file?" in front of it (promotion analysis F-016). */
describe('FileRow - replacing a file, and deleting the last one', () => {
  beforeEach(() => {
    setActivePinia(createPinia());
    useAuthStore().user = { id: 1, role: 'employee', file_preview_enabled: true } as MeResponse;
  });

  function row(props: { canReplace?: boolean; canDelete?: boolean; endsShare?: 'share' | 'link' } = {}) {
    const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
    return mount(FileRow, { props: { file: FILE, ...props }, global: { plugins: [i18n] } });
  }

  it('offers Replace only where the page allows it, and hands the file to the page', async () => {
    expect(row().find('[data-testid="file-replace"]').exists()).toBe(false);
    const w = row({ canReplace: true });
    await w.get('[data-testid="file-replace"]').trigger('click');
    expect(w.emitted('replace')).toEqual([[FILE]]);
  });

  it('says what deleting the last file ends, before it deletes', async () => {
    const asked: string[] = [];
    vi.spyOn(useUiStore(), 'confirm').mockImplementation((opts) => {
      asked.push(opts.message);
      return Promise.resolve(false);
    });
    const press = async (w: ReturnType<typeof row>) => {
      const del = w.findAll('button').find((b) => b.text() === en.files.actions.delete);
      if (!del) throw new Error('no Delete button');
      await del.trigger('click');
    };

    await press(row({ canDelete: true }));
    await press(row({ canDelete: true, endsShare: 'share' }));
    await press(row({ canDelete: true, endsShare: 'link' }));

    expect(asked).toEqual([
      en.files.actions.delete_confirm,
      en.files.actions.delete_last_confirm,
      en.files.actions.delete_last_link_confirm,
    ]);
  });
});
