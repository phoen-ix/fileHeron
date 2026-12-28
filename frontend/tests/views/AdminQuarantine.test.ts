/* The Release / Purge dialog is a ModalShell, and it stays open while its
 * request runs: Escape, a backdrop click or Cancel closed it mid-Purge, the
 * request still ran, and its toast arrived for a dialog that was gone
 * (audit 2026-12, F3-12). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

import { click, press } from '../helpers/user';

const FILE = {
  file_id: 'f-1',
  filename: 'eicar.txt',
  size_bytes: 68,
  recipients: { user_name: 'Bob', user_role: 'client', group_name: 'Team', more: 2 },
  recipients_summary: 'Bob (client), Team (group), +2 more',
  uploader: { display_name: 'Alice', email: 'alice@x.test', role: 'employee' },
  share_subject: 'Docs',
  uploaded_at: '2026-12-01T10:00:00',
};

const api = vi.hoisted(() => ({
  adminListFiles: vi.fn(),
  adminQuarantinePurge: vi.fn(),
  adminQuarantineRelease: vi.fn(),
}));
vi.mock('@/api/admin', () => ({ ...api, adminQuarantineDownload: vi.fn() }));
const pushToast = vi.hoisted(() => vi.fn());
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast }) }));

import AdminQuarantine from '@/views/AdminQuarantine.vue';

const mounted: { unmount: () => void }[] = [];
type Page = Awaited<ReturnType<typeof mountPage>>;

async function mountPage() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminQuarantine, { attachTo: document.body, global: { plugins: [i18n], stubs: { Pager: true } } });
  mounted.push(w);
  await flushPromises();
  return w;
}

function rowButton(w: Page, text: string) {
  const b = w.findAll('tbody button').find((x) => x.text() === text);
  if (!b) throw new Error(`no row button ${text}`);
  return b;
}

function dialog(w: Page) {
  return w.find('[role="dialog"]');
}

function dialogButton(w: Page, text: string) {
  const b = dialog(w)
    .findAll('button')
    .find((x) => x.text() === text);
  if (!b) throw new Error(`no dialog button ${text}`);
  return b;
}

beforeEach(() => {
  Object.values(api).forEach((f) => {
    f.mockReset();
  });
  pushToast.mockReset();
  api.adminListFiles.mockResolvedValue({ data: { items: [FILE], total: 1 } });
});

afterEach(() => {
  mounted.splice(0).forEach((w) => {
    w.unmount();
  });
});

describe('the quarantine list', () => {
  it('words who the file went to itself, the role by its name', async () => {
    const w = await mountPage();
    expect(w.find('tbody tr').text()).toContain('Bob (Client), Team (group), +2 more');
  });
});

describe('the quarantine dialog', () => {
  it('is a modal dialog that Escape closes while nothing runs', async () => {
    const w = await mountPage();
    await click(rowButton(w, en.admin_quarantine.btn.purge));
    expect(dialog(w).attributes('aria-modal')).toBe('true');
    expect(dialog(w).attributes('aria-label')).toBe(en.admin_quarantine.confirm.purge_title);

    await press('Escape');
    expect(dialog(w).exists()).toBe(false);
    expect(api.adminQuarantinePurge).not.toHaveBeenCalled();
  });

  it('stays open through Escape, a backdrop click and Cancel while the Purge runs', async () => {
    let answer: (v: unknown) => void = () => undefined;
    api.adminQuarantinePurge.mockReturnValue(
      new Promise((r) => {
        answer = r;
      }),
    );
    const w = await mountPage();
    await click(rowButton(w, en.admin_quarantine.btn.purge));
    await click(dialogButton(w, en.admin_quarantine.confirm.confirm_purge));
    expect(api.adminQuarantinePurge).toHaveBeenCalledWith('f-1');

    await press('Escape');
    expect(dialog(w).exists()).toBe(true);
    await click(w.find('.fh-modal-backdrop'));
    expect(dialog(w).exists()).toBe(true);
    const cancel = dialogButton(w, en.admin_quarantine.confirm.cancel);
    expect(cancel.attributes('disabled')).toBeDefined();
    await click(cancel);
    expect(dialog(w).exists()).toBe(true);

    api.adminListFiles.mockResolvedValue({ data: { items: [], total: 0 } });
    answer({ data: null });
    await flushPromises();
    expect(dialog(w).exists()).toBe(false);
    expect(pushToast).toHaveBeenCalledWith(en.admin_quarantine.toast.purged, 'success');
  });

  it('can be closed again once a failed Purge has answered', async () => {
    api.adminQuarantinePurge.mockRejectedValue(new Error('nope'));
    const w = await mountPage();
    await click(rowButton(w, en.admin_quarantine.btn.purge));
    await click(dialogButton(w, en.admin_quarantine.confirm.confirm_purge));
    await flushPromises();
    expect(pushToast).toHaveBeenCalledWith(expect.any(String), 'error');
    expect(dialog(w).exists()).toBe(true);

    await press('Escape');
    expect(dialog(w).exists()).toBe(false);
  });
});
