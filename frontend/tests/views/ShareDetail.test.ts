/* The share page lists the addresses without an account that the public link
 * was mailed to. Mounted for real: a template change that only unit tests and
 * a type check had seen shipped once already (v2.17.1's sidebar), and this
 * block sits between two existing v-if blocks. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({ getShare: vi.fn(), decideAddedFiles: vi.fn(), approveShare: vi.fn() }));
vi.mock('@/api/shares', () => ({
  getShare: (id: string) => api.getShare(id),
  approveShare: api.approveShare,
  decideAddedFiles: api.decideAddedFiles,
  deleteShare: vi.fn(),
  expireShareNow: vi.fn(),
  registerFilesAdded: vi.fn(),
  rejectShare: vi.fn(),
  resubmitShare: vi.fn(),
  updateShareDownloadLimit: vi.fn(),
  updateShareExpiry: vi.fn(),
}));
vi.mock('vue-router', () => ({ useRoute: () => ({ params: { id: 's1' } }) }));
vi.mock('@/composables/useUploadLeaveGuard', () => ({ useUploadLeaveGuard: () => {} }));
vi.mock('@/composables/useUpload', async () => {
  const { computed, ref } = await import('vue');
  return {
    useUpload: () => ({
      items: ref([{ uid: 'u1', file: { name: 'a.bin', size: 1 }, state: 'queued' }]),
      isActive: computed(() => false),
      log: ref([]),
      add: vi.fn(),
      remove: vi.fn(),
      retry: vi.fn(),
      reset: vi.fn(),
      start: vi.fn(async () => {}),
    }),
  };
});

import { useAuthStore } from '@/stores/auth';
import { useSiteStore } from '@/stores/site';
import { useUiStore } from '@/stores/ui';
import type { MeResponse, ShareResponse } from '@/types/api';
import ShareDetail from '@/views/ShareDetail.vue';

function share(over: Partial<ShareResponse> = {}): ShareResponse {
  return {
    id: 's1',
    kind: 'outbound',
    state: 'active',
    subject: 'Q3 figures',
    effective_subject: 'Q3 figures',
    message: 'See attached.',
    created_at: '2026-09-28T08:00:00',
    expires_at: null,
    created_by_id: 1,
    recipient_user_ids: [],
    recipient_groups: [{ id: 3, name: 'Finance' }],
    files: [],
    download_limit: null,
    downloads_remaining: null,
    public_link: null,
    rejection_reason: null,
    approval_decided_at: null,
    viewer_can_approve: false,
    public_link_summary: null,
    content_fingerprint: null,
    files_awaiting_review: [],
    external_recipients: [],
    ...over,
  };
}

async function mountPage(data: ShareResponse) {
  api.getShare.mockResolvedValue({ data });
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(ShareDetail, {
    global: {
      plugins: [i18n],
      stubs: {
        FileRow: true,
        PublicLinkPanel: true,
        FileUploadArea: true,
        ExpiryPicker: true,
        FilePreviewModal: true,
        RouterLink: true,
      },
    },
  });
  await flushPromises();
  return w;
}

beforeEach(() => {
  setActivePinia(createPinia());
  useAuthStore().user = { id: 1, role: 'employee' } as MeResponse;
  api.getShare.mockReset();
});

// The page listed a share's groups and outside addresses but not the PEOPLE it
// was sent to: the detail response carried bare ids (2026-11-21, found by an
// e2e journey that looked for the two names it had just picked).
describe('ShareDetail - the people it was sent to', () => {
  const PEOPLE = [
    { kind: 'user' as const, id: 7, label: 'Adam Colleague', role: 'employee' },
    { kind: 'user' as const, id: 8, label: 'Zoe Client', role: 'client' },
  ];

  it('names them, with their role, beside the groups', async () => {
    const w = await mountPage(share({ recipient_user_ids: [7, 8], recipient_users: PEOPLE }));

    const block = w.find('[data-testid="recipient-people"]');
    expect(block.exists()).toBe(true);
    expect(block.text()).toContain(en.share_detail.targeted_people);
    const chips = block.findAll('.group-chip').map((c) => c.text().replace(/\s+/g, ' '));
    expect(chips).toEqual(['◆ Adam Colleague Employee', '◆ Zoe Client Client']);
    // The neighbouring blocks still render - the new v-if did not capture them.
    expect(w.text()).toContain('Finance');
    expect(w.find('.message').text()).toBe('See attached.');
  });

  it('shows no such row to a viewer who is sent none, or by an older server', async () => {
    const recipient = await mountPage(share({ recipient_user_ids: [1], recipient_users: [] }));
    expect(recipient.find('[data-testid="recipient-people"]').exists()).toBe(false);
    expect(recipient.text()).toContain('Finance');

    const older = await mountPage(share({ recipient_users: undefined }));
    expect(older.find('[data-testid="recipient-people"]').exists()).toBe(false);
  });
});

describe('ShareDetail - recipients without an account', () => {
  it('says per address whether its link mail went out, beside the groups and message', async () => {
    const w = await mountPage(
      share({
        external_recipients: ['ext@example.com', 'two@example.com'],
        external_recipients_emailed: true,
        external_recipient_status: [
          { email: 'ext@example.com', link_status: 'emailed', emailed_at: '2026-12-01T10:00:00' },
          { email: 'two@example.com', link_status: 'pending', emailed_at: null },
        ],
      }),
    );

    const block = w.find('[data-testid="external-recipients"]');
    expect(block.exists()).toBe(true);
    expect(block.text()).toContain(en.share_detail.external_recipients);
    const chips = block.findAll('.group-chip').map((c) => c.text().replace(/\s+/g, ' '));
    expect(chips).toEqual([
      `↗ ext@example.com ${en.share_detail.external_link_emailed}`,
      `↗ two@example.com ${en.share_detail.external_link_pending}`,
    ]);
    // The neighbouring blocks still render - the new v-if did not capture them.
    expect(w.text()).toContain('Finance');
    expect(w.find('.message').text()).toBe('See attached.');
  });

  it.each([
    ['not_sent', en.share_detail.external_link_not_sent],
    ['not_requested', en.share_detail.external_link_not_requested],
  ] as const)('names a link that was not mailed (%s)', async (status, words) => {
    const w = await mountPage(
      share({
        external_recipients: ['ext@example.com'],
        external_recipients_emailed: status === 'not_sent',
        external_recipient_status: [{ email: 'ext@example.com', link_status: status, emailed_at: null }],
      }),
    );
    const block = w.find('[data-testid="external-recipients"]');
    expect(block.text()).toContain(words);
    expect(block.text()).not.toContain(en.share_detail.external_link_emailed);
  });

  it('fetches the share again while a link mail is pending, until it went out', async () => {
    vi.useFakeTimers();
    try {
      const pending = share({
        external_recipients: ['ext@example.com'],
        external_recipient_status: [{ email: 'ext@example.com', link_status: 'pending', emailed_at: null }],
      });
      const sent = share({
        external_recipients: ['ext@example.com'],
        external_recipient_status: [
          { email: 'ext@example.com', link_status: 'emailed', emailed_at: '2026-12-12T10:00:00' },
        ],
      });
      const w = await mountPage(pending);
      expect(w.find('[data-testid="external-recipients"]').text()).toContain(en.share_detail.external_link_pending);
      expect(api.getShare).toHaveBeenCalledTimes(1);

      api.getShare.mockResolvedValue({ data: sent });
      await vi.advanceTimersByTimeAsync(5000);
      await flushPromises();
      expect(api.getShare).toHaveBeenCalledTimes(2);
      expect(w.find('[data-testid="external-recipients"]').text()).toContain(en.share_detail.external_link_emailed);

      // Nothing pending any more: no further requests.
      await vi.advanceTimersByTimeAsync(20_000);
      expect(api.getShare).toHaveBeenCalledTimes(2);
      w.unmount();
    } finally {
      vi.useRealTimers();
    }
  });

  it('renders nothing when there are none, or the viewer is not shown them', async () => {
    const w = await mountPage(share({ external_recipients: [] }));
    expect(w.find('[data-testid="external-recipients"]').exists()).toBe(false);
    expect(w.find('.message').exists()).toBe(true);

    const older = await mountPage(share({ external_recipients: undefined }));
    expect(older.find('[data-testid="external-recipients"]').exists()).toBe(false);
  });

  it('shows a preset expiry that has not started as counting from ready', async () => {
    const w = await mountPage(share({ expires_at: null, expires_in_sec: 3600 }));
    expect(w.text()).toContain('1 hour after the files are ready');
    expect(w.text()).not.toContain(en.expiry.never_label);
  });
});

// The server refuses every upload in maintenance mode, and the new-share form
// says so before sending. "+ Add files" on an existing share did not: the file
// was sent, failed, and only then gave the reason (2026-11-22).
describe('ShareDetail - adding files during maintenance mode', () => {
  beforeEach(() => {
    useAuthStore().user = { id: 1, role: 'employee' } as MeResponse;
  });

  async function openPanel() {
    const w = await mountPage(share());
    await w.get('[data-testid="add-files-toggle"]').trigger('click');
    return w;
  }

  it('does not send, and says why', async () => {
    useSiteStore().maintenance = { enabled: true, message: '' };
    const w = await openPanel();

    expect(w.get('[data-testid="add-files-submit"]').attributes('disabled')).toBeDefined();
    const reason = w.get('[data-testid="add-files-blocked"]');
    expect(reason.text()).toBe(en.share_create.blockers.maintenance);
    expect(w.get('[data-testid="add-files-submit"]').attributes('aria-describedby')).toBe(reason.attributes('id'));

    useSiteStore().maintenance = { enabled: false, message: '' };
    await flushPromises();
    expect(w.find('[data-testid="add-files-blocked"]').exists()).toBe(false);
    expect(w.get('[data-testid="add-files-submit"]').attributes('disabled')).toBeUndefined();
  });

  it('sends as before when there is no maintenance', async () => {
    const w = await openPanel();
    expect(w.find('[data-testid="add-files-blocked"]').exists()).toBe(false);
    expect(w.get('[data-testid="add-files-submit"]').attributes('disabled')).toBeUndefined();
  });
});

type Page = Awaited<ReturnType<typeof mountPage>>;
function button(w: Page, text: string) {
  const found = w.findAll('button').find((b) => b.text() === text);
  if (!found) throw new Error(`no "${text}" button`);
  return found;
}
const OWNER = { id: 1, role: 'employee' };
const ADMIN = { id: 5, role: 'admin' };
const APPROVER = { id: 2, role: 'employee' };
const RECIPIENT = { id: 7, role: 'client' };

// "Discard added files" hard-deleted every file awaiting review on one click,
// right beside "Release added files", and could not carry a reason: the only
// reason field rendered for a held share. It now asks, like rejecting a share.
describe('ShareDetail - discarding files added after approval', () => {
  const withAdded = () => share({ files_awaiting_review: ['f9'], content_fingerprint: 'abc123' });

  beforeEach(() => {
    useAuthStore().user = APPROVER as MeResponse;
    api.decideAddedFiles.mockReset().mockResolvedValue({ data: share() });
  });

  it('takes a reason and a second, explicit click before it deletes anything', async () => {
    const w = await mountPage(withAdded());
    await button(w, en.approvals.added_files_reject_cta).trigger('click');
    expect(api.decideAddedFiles).not.toHaveBeenCalled();

    const form = w.get('[data-testid="discard-added-form"]');
    expect(form.get('button[type="submit"]').classes()).toContain('fh-btn-danger');
    expect(form.get('button[type="submit"]').text()).toBe(en.approvals.added_files_confirm_reject_cta);
    await form.get('textarea').setValue('  Wrong version of the contract.  ');
    await form.trigger('submit');
    await flushPromises();

    expect(api.decideAddedFiles).toHaveBeenCalledTimes(1);
    expect(api.decideAddedFiles).toHaveBeenCalledWith('s1', false, 'abc123', 'Wrong version of the contract.');
    expect(w.find('[data-testid="discard-added-form"]').exists()).toBe(false);
  });

  it('Cancel leaves the files alone', async () => {
    const w = await mountPage(withAdded());
    await button(w, en.approvals.added_files_reject_cta).trigger('click');
    await w.get('[data-testid="discard-added-form"] button[type="button"]').trigger('click');

    expect(w.find('[data-testid="discard-added-form"]').exists()).toBe(false);
    expect(button(w, en.approvals.added_files_approve_cta).exists()).toBe(true);
    expect(api.decideAddedFiles).not.toHaveBeenCalled();
  });

  it('releasing them stays one click', async () => {
    const w = await mountPage(withAdded());
    await button(w, en.approvals.added_files_approve_cta).trigger('click');
    await flushPromises();
    expect(api.decideAddedFiles).toHaveBeenCalledWith('s1', true, 'abc123', null);
  });

  // The sender added more while the approver had the form open: the server
  // refuses the decision and the page reloads the new set. The form stayed
  // armed, so one more click deleted files nobody had looked at.
  it('closes the form when the files changed meanwhile, and keeps the reason', async () => {
    api.decideAddedFiles.mockReset().mockRejectedValue({
      isAxiosError: true,
      response: { status: 409, data: { error: 'x', code: 'CONTENT_CHANGED', details: null, request_id: 'r' } },
    });
    const w = await mountPage(withAdded());
    await button(w, en.approvals.added_files_reject_cta).trigger('click');
    await w.get('[data-testid="discard-added-form"] textarea').setValue('Wrong version of the contract.');
    await w.get('[data-testid="discard-added-form"]').trigger('submit');
    await flushPromises();

    expect(api.decideAddedFiles).toHaveBeenCalledTimes(1);
    expect(api.getShare).toHaveBeenCalledTimes(2);
    expect(w.find('[data-testid="discard-added-form"]').exists()).toBe(false);
    await button(w, en.approvals.added_files_reject_cta).trigger('click');
    expect(w.get<HTMLTextAreaElement>('[data-testid="discard-added-form"] textarea').element.value).toBe(
      'Wrong version of the contract.',
    );
    expect(api.decideAddedFiles).toHaveBeenCalledTimes(1);
  });

  // Releasing them puts them behind the share's live public link at once; the
  // warning the held-share approve box carries was missing here (B3-11). The
  // server now hands the deciding approver the link's summary for exactly this.
  // The link is already live, so the words are this decision's own.
  const LINK = { download_limit: null, downloads_remaining: null, created_at: '2026-09-28T08:00:00' };
  const withLink = (hasPassword: boolean) =>
    share({ ...withAdded(), public_link_summary: { ...LINK, has_password: hasPassword } });
  const warnings = [
    en.approvals.added_files_public_link_warning,
    en.approvals.added_files_public_link_warning_password,
    en.approvals.public_link_warning,
    en.approvals.public_link_warning_password,
  ];
  it.each([
    ['an open link', false, en.approvals.added_files_public_link_warning],
    ['a password-protected link', true, en.approvals.added_files_public_link_warning_password],
  ] as const)('warns that releasing them publishes them on %s', async (_link, hasPassword, warning) => {
    const w = await mountPage(withLink(hasPassword));

    const box = w.findAll('.approval-box').find((b) => b.text().includes(en.approvals.added_files_approve_cta));
    if (!box) throw new Error('no decision box for the added files');
    const notices = box.findAll('.fh-notice').map((n) => n.text());
    expect(notices).toContain(warning);
    expect(notices).not.toContain(en.approvals.public_link_warning);
    expect(notices).not.toContain(en.approvals.public_link_warning_password);
  });

  // The sender is told the files await review, and decides nothing.
  it('does not warn the sender, who cannot release them', async () => {
    useAuthStore().user = OWNER as MeResponse;
    const w = await mountPage(withLink(false));
    expect(w.find('.approval-box').exists()).toBe(true);
    for (const warning of warnings) expect(w.text()).not.toContain(warning);
  });

  it('warns of no link where the share has none', async () => {
    const w = await mountPage(withAdded());
    for (const warning of warnings) expect(w.text()).not.toContain(warning);
  });
});

// approve_share refuses a held share whose expiry has passed and tells the
// approver the sender must extend it; the server lets the sender (or an admin)
// change the expiry of a held share. The page offered Edit only on an active
// one, so the sender could only discard the share and send it again.
describe('ShareDetail - the expiry of a held share', () => {
  const expiryEdit = (w: Page) => {
    const expiry = w.findAll('.meta-row .fh-kv').find((kv) => kv.text().startsWith(en.share_detail.expires));
    if (!expiry) throw new Error('no expiry on the page');
    return expiry.find('button');
  };

  // A preset ("7 days after it is ready") cannot pass before the share is
  // ready, and the picker here sets a date counted from NOW, which replaces
  // the preset: a slow approval then ran it out. Only a typed date is offered.
  const WEEK = 7 * 24 * 3600;
  it.each([
    ['its sender', OWNER, 'pending_approval', null, true],
    ['an admin', ADMIN, 'pending_approval', null, true],
    ['the approver', APPROVER, 'pending_approval', null, false],
    ['its sender, once rejected', OWNER, 'rejected', null, false],
    ['its sender, while active', OWNER, 'active', null, true],
    ['its sender, with a preset', OWNER, 'pending_approval', WEEK, false],
    ['an admin, with a preset', ADMIN, 'pending_approval', WEEK, false],
  ] as const)('%s may change it: %s, %s, preset %s', async (_who, user, state, preset, allowed) => {
    useAuthStore().user = user as MeResponse;
    const w = await mountPage(
      share({ state, expires_at: preset ? null : '2026-01-02T10:00:00', expires_in_sec: preset }),
    );

    const edit = expiryEdit(w);
    expect(edit.exists()).toBe(allowed);
    if (allowed) {
      await edit.trigger('click');
      expect(w.findComponent({ name: 'ExpiryPicker' }).exists()).toBe(true);
    }
  });

  it('tells the approver the sender must extend it', async () => {
    useAuthStore().user = APPROVER as MeResponse;
    api.approveShare.mockReset().mockRejectedValue({
      isAxiosError: true,
      response: { status: 409, data: { error: 'x', code: 'SHARE_EXPIRY_PASSED', details: null, request_id: 'r' } },
    });
    const w = await mountPage(
      share({ state: 'pending_approval', viewer_can_approve: true, content_fingerprint: 'abc123' }),
    );
    const toast = vi.spyOn(useUiStore(), 'pushToast');
    await button(w, en.approvals.approve_cta).trigger('click');
    await flushPromises();

    expect(api.approveShare).toHaveBeenCalledWith('s1', 'abc123');
    expect(toast).toHaveBeenCalledWith(en.errors.SHARE_EXPIRY_PASSED, 'error');
    expect(en.errors.SHARE_EXPIRY_PASSED).toMatch(/expiry .*passed.*sender must extend/i);
  });
});

// The server lets an admin attach, re-view, limit and revoke a share's public
// link - an approved share's owner is told to ask an admin for one - but the
// panel rendered for the owner alone.
describe('ShareDetail - the public link panel', () => {
  it.each([
    ['the owner', OWNER, 'active', true],
    ['an admin', ADMIN, 'active', true],
    ['an employee approver', APPROVER, 'active', false],
    ['a recipient', RECIPIENT, 'active', false],
    ['the owner of a held share', OWNER, 'pending_approval', false],
    ['an admin on an ended share', ADMIN, 'expired', false],
  ] as const)('%s', async (_who, user, state, shown) => {
    useAuthStore().user = user as MeResponse;
    const w = await mountPage(share({ state }));
    const panel = w.findComponent({ name: 'PublicLinkPanel' });
    expect(panel.exists()).toBe(shown);
    if (shown) expect(panel.props('notOwner')).toBe(user.id !== OWNER.id);
  });
});

// Download, Preview and "Download all (ZIP)" were offered to whoever could see
// the page; the byte routes refused an approver while "approvers may open
// files" is off, and everyone once the download budget was spent - the ZIP
// button went, the per-file buttons stayed and answered 410 (F2-14).
describe('ShareDetail - offers only the bytes the server will hand over', () => {
  const CLEAN = {
    id: 'f1',
    original_filename: 'a.txt',
    mime_type: 'text/plain',
    size_bytes: 3,
    state: 'clean' as const,
    created_at: '2026-09-28T08:00:00',
    finalized_at: '2026-09-28T08:00:00',
    sha256_hex: null,
  };

  function offered(w: Page) {
    const row = w.findComponent({ name: 'FileRow' });
    return {
      zip: w.findAll('button').some((b) => b.text() === en.share_detail.download_all_zip),
      files: row.props('noFetch') !== true,
    };
  }

  it.each([
    ['a viewer the server serves', { viewer_can_fetch_files: true }, true],
    ['an older answer without the flag', {}, true],
    ['an approver without content review', { viewer_can_fetch_files: false }, false],
    ['anyone once the budget is spent', { download_limit: 2, downloads_remaining: 0 }, false],
  ] as const)('%s', async (_who, over, served) => {
    const w = await mountPage(share({ files: [CLEAN], ...over }));
    expect(offered(w)).toEqual({ zip: served, files: served });
  });
});

/* Who may move the expiry or the download limit, and who may end a share, is
 * the server's rule and rides on the share: for a client's upload every
 * employee may, and the client who sent it may only end it. The page decided it
 * by "owner or admin", so an employee had no control on a client's upload and
 * the client had all of them. */
describe('ShareDetail - who gets the expiry, limit and end controls', () => {
  const controls = (w: Page) => ({
    expiry: w.find('[data-testid="edit-expiry"]').exists(),
    limit: w.find('[data-testid="edit-limit"]').exists(),
    end: w.find('.owner-actions').exists(),
  });
  const upload = (over: Partial<ShareResponse>) => share({ kind: 'inbound', created_by_id: 7, ...over });

  it('an employee on a client upload gets all three', async () => {
    const w = await mountPage(upload({ viewer_can_change_lifetime: true, viewer_can_end: true }));
    expect(controls(w)).toEqual({ expiry: true, limit: true, end: true });
  });

  it('the client who sent it may end it and change nothing', async () => {
    useAuthStore().user = RECIPIENT as MeResponse;
    const w = await mountPage(upload({ viewer_can_change_lifetime: false, viewer_can_end: true }));
    expect(controls(w)).toEqual({ expiry: false, limit: false, end: true });
  });

  it('a recipient of what staff sent gets none', async () => {
    useAuthStore().user = RECIPIENT as MeResponse;
    const w = await mountPage(share({ viewer_can_change_lifetime: false, viewer_can_end: false }));
    expect(controls(w)).toEqual({ expiry: false, limit: false, end: false });
  });

  it('an older server, which sends neither flag, is read as owner-or-admin', async () => {
    expect(controls(await mountPage(share({ created_by_id: 1 })))).toEqual({ expiry: true, limit: true, end: true });
    expect(controls(await mountPage(share({ created_by_id: 9 })))).toEqual({ expiry: false, limit: false, end: false });
  });
});
