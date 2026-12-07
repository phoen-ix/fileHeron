/* A file row offers Download and Preview only when the server will hand the
 * viewer the bytes: the share page passes `noFetch` for a spent download
 * budget or an approver who may not open files (F2-14). */
import { mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { describe, expect, it } from 'vitest';

import en from '@/i18n/locales/en.json';

import FileRow from '@/components/FileRow.vue';
import { useAuthStore } from '@/stores/auth';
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
