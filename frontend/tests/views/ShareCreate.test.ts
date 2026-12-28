/* "Create + send" used to go grey with nothing on the page saying why - a typed
 * but unpicked recipient was the case that prompted this (2026-09-28). The
 * button's state is now derived from a visible list of reasons, and a share to
 * an address with no account always carries the public link that reaches it. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { defineComponent, h } from 'vue';
import type { ComponentPublicInstance } from 'vue';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({
  createShare: vi.fn(),
  deleteShare: vi.fn<(id: string) => Promise<unknown>>(),
  registerFilesAdded: vi.fn(),
  inviteUser: vi.fn(),
  getInviteInfo: vi.fn<() => Promise<unknown>>(),
}));
vi.mock('@/api/shares', () => ({
  createShare: (p: unknown) => api.createShare(p),
  deleteShare: (id: string) => api.deleteShare(id),
  registerFilesAdded: (...a: unknown[]) => api.registerFilesAdded(...a),
}));
vi.mock('@/api/account', () => ({
  inviteUser: (p: unknown) => api.inviteUser(p),
  getInviteInfo: () => api.getInviteInfo(),
}));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn(), back: vi.fn() }) }));
vi.mock('@/composables/useUploadLeaveGuard', () => ({ useUploadLeaveGuard: () => {} }));
vi.mock('@/composables/useUpload', async () => {
  const { computed, ref } = await import('vue');
  const items = ref<unknown[]>([]);
  return {
    __items: items,
    useUpload: () => ({
      items,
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

import * as uploadModule from '@/composables/useUpload';
import { useAuthStore } from '@/stores/auth';
import { useSiteStore } from '@/stores/site';
import { useUiStore } from '@/stores/ui';
import type { MeResponse } from '@/types/api';
import ShareCreate from '@/views/ShareCreate.vue';

const uploadItems = (uploadModule as unknown as { __items: { value: unknown[] } }).__items;

const RecipientPickerStub = defineComponent({
  name: 'RecipientPicker',
  props: ['modelValue', 'disabled', 'allowExternal', 'canPublicLink', 'isAdmin'],
  emits: ['update:modelValue', 'update:pending'],
  setup: () => () => h('div', { class: 'recipient-picker-stub' }),
});
const ExpiryPickerStub = defineComponent({
  name: 'ExpiryPicker',
  props: ['modelValue', 'relative', 'fromReady', 'disabled'],
  emits: ['update:modelValue', 'update:relative'],
  mounted() {
    this.$emit('update:modelValue', '2030-01-01T10:00');
  },
  render: () => h('div'),
});

function mountView(user: Partial<MeResponse> = {}) {
  const auth = useAuthStore();
  auth.user = {
    id: 1,
    email: 'emp@test.local',
    display_name: 'Emp',
    role: 'employee',
    can_create_public_link: true,
    can_share_external: false,
    offer_invite_on_external: false,
    share_notify_recipients_default: true,
    ...user,
  } as MeResponse;
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(ShareCreate, {
    global: {
      plugins: [i18n],
      stubs: {
        RecipientPicker: RecipientPickerStub,
        ExpiryPicker: ExpiryPickerStub,
        FileUploadArea: true,
        ShareUploadProgress: true,
      },
    },
  });
}

const picker = (w: ReturnType<typeof mountView>) => w.findComponent(RecipientPickerStub);
const submitBtn = (w: ReturnType<typeof mountView>) => w.find('button[type="submit"]');
const blockerText = (w: ReturnType<typeof mountView>) =>
  w.find('[data-testid="submit-blockers"]').exists() ? w.find('[data-testid="submit-blockers"]').text() : '';

function queueOneFile() {
  uploadItems.value = [{ uid: 'u1', file: { name: 'a.bin', size: 1 }, state: 'queued' }];
}

beforeEach(() => {
  setActivePinia(createPinia());
  uploadItems.value = [];
  api.createShare.mockReset();
  api.inviteUser.mockReset();
  api.registerFilesAdded.mockReset();
  api.registerFilesAdded.mockResolvedValue({ data: {} });
  api.createShare.mockResolvedValue({ data: { id: 's1', state: 'active', public_link: null } });
  api.inviteUser.mockResolvedValue({ data: { ok: true } });
  api.getInviteInfo.mockReset();
  api.getInviteInfo.mockResolvedValue({ data: { valid_hours: 168, sends_mail: true } });
});

describe('ShareCreate', () => {
  it('lists every reason the button is disabled, and none once it is not', async () => {
    const w = mountView();
    await flushPromises();
    expect(submitBtn(w).attributes('disabled')).toBeDefined();
    expect(blockerText(w)).toContain(en.share_create.blockers.no_files);
    expect(blockerText(w)).toContain(en.share_create.blockers.no_recipient_or_link);
    expect(submitBtn(w).attributes('aria-describedby')).toBe('share-create-blockers');

    queueOneFile();
    picker(w).vm.$emit('update:pending', { text: 'anna', noAccount: false });
    await flushPromises();
    expect(submitBtn(w).attributes('disabled')).toBeDefined();
    expect(blockerText(w)).toContain('“anna” is typed in Recipients but not picked');
    expect(blockerText(w)).not.toContain(en.share_create.blockers.no_files);

    picker(w).vm.$emit('update:pending', { text: '', noAccount: false });
    picker(w).vm.$emit('update:modelValue', { user_ids: [5], group_ids: [], emails: [] });
    await flushPromises();
    expect(w.find('[data-testid="submit-blockers"]').exists()).toBe(false);
    expect(submitBtn(w).attributes('disabled')).toBeUndefined();
  });

  // In maintenance mode the form still sent: the share was created EMPTY, and
  // only then was the upload refused (found by the maintenance use case,
  // 2026-11-21). The reason is a blocker like any other, and it goes when the
  // banner does.
  it('does not send while maintenance mode is on, and says why', async () => {
    const site = useSiteStore();
    site.maintenance = { enabled: true, message: '' };
    const w = mountView();
    queueOneFile();
    picker(w).vm.$emit('update:modelValue', { user_ids: [5], group_ids: [], emails: [] });
    await flushPromises();

    expect(blockerText(w)).toContain(en.share_create.blockers.maintenance);
    expect(submitBtn(w).attributes('disabled')).toBeDefined();
    await w.find('form').trigger('submit');
    expect(api.createShare).not.toHaveBeenCalled();

    site.maintenance = { enabled: false, message: '' };
    await flushPromises();
    expect(w.find('[data-testid="submit-blockers"]').exists()).toBe(false);
    expect(submitBtn(w).attributes('disabled')).toBeUndefined();
  });

  it('an address without an account locks the public link on and sends it', async () => {
    const w = mountView({ can_share_external: true });
    await flushPromises();
    expect(picker(w).props('allowExternal')).toBe(true);

    queueOneFile();
    picker(w).vm.$emit('update:modelValue', {
      user_ids: [],
      group_ids: [],
      emails: ['ext@example.com'],
    });
    await flushPromises();

    const toggle = w.find('.public-link-section input[type="checkbox"]');
    expect((toggle.element as HTMLInputElement).checked).toBe(true);
    expect(toggle.attributes('disabled')).toBeDefined();
    expect(w.text()).toContain(en.share_create.public_link.required_for_external);

    await w.find('form').trigger('submit');
    await flushPromises();
    const payload = api.createShare.mock.calls[0][0];
    expect(payload.recipients.emails).toEqual(['ext@example.com']);
    expect(payload.public_link).not.toBeNull();
  });

  it('never tells anyone to pick an address with no account from the list', async () => {
    // The 2026-09-28 11:44 dead end: the address could not be added, the hint
    // said to attach a public link, and the blocker said "choose it from the
    // list" - impossible advice, with the link already attached.
    const w = mountView();
    await flushPromises();
    queueOneFile();
    await w.find('.public-link-section input[type="checkbox"]').setValue(true);
    picker(w).vm.$emit('update:pending', {
      text: 'lena.huber@outside.example',
      noAccount: true,
    });
    await flushPromises();
    expect(blockerText(w)).toContain('has no account, so it can');
    expect(blockerText(w)).not.toContain('Choose it from the list');
    expect(blockerText(w)).not.toContain('Recipients without an account');
    expect(picker(w).props('isAdmin')).toBe(false);
  });

  it('points an admin at the switch in the blocker too', async () => {
    const w = mountView({ role: 'admin' });
    await flushPromises();
    picker(w).vm.$emit('update:pending', {
      text: 'lena.huber@outside.example',
      noAccount: true,
    });
    await flushPromises();
    expect(picker(w).props('isAdmin')).toBe(true);
    expect(blockerText(w)).toContain('Recipients without an account');
  });

  it('lets the sender decide whether the addresses get the link by email', async () => {
    const w = mountView({ can_share_external: true });
    await flushPromises();
    expect(w.find('[data-testid="email-link"]').exists()).toBe(false);

    queueOneFile();
    picker(w).vm.$emit('update:modelValue', {
      user_ids: [],
      group_ids: [],
      emails: ['ext@example.com'],
    });
    await flushPromises();
    const box = w.find('[data-testid="email-link"] input[type="checkbox"]');
    expect((box.element as HTMLInputElement).checked).toBe(true);

    await box.setValue(false);
    await w.find('form').trigger('submit');
    await flushPromises();
    expect(api.createShare.mock.calls[0][0].email_external_link).toBe(false);
  });

  it('asks about invites only when the admin turned it on, and invites only the ticked', async () => {
    const plain = mountView({ can_share_external: true });
    await flushPromises();
    picker(plain).vm.$emit('update:modelValue', {
      user_ids: [],
      group_ids: [],
      emails: ['a@example.com'],
    });
    await flushPromises();
    expect(plain.find('[data-testid="invite-offer"]').exists()).toBe(false);
    plain.unmount();

    const w = mountView({ can_share_external: true, offer_invite_on_external: true });
    await flushPromises();
    queueOneFile();
    picker(w).vm.$emit('update:modelValue', {
      user_ids: [],
      group_ids: [],
      emails: ['a@example.com', 'b@example.com'],
    });
    await flushPromises();
    const offer = w.find('[data-testid="invite-offer"]');
    expect(offer.exists()).toBe(true);
    const boxes = offer.findAll('input[type="checkbox"]');
    expect(boxes).toHaveLength(2);
    expect(boxes.every((b) => !(b.element as HTMLInputElement).checked)).toBe(true);

    await boxes[1].setValue(true);
    await w.find('form').trigger('submit');
    await flushPromises();
    expect(api.inviteUser).toHaveBeenCalledTimes(1);
    expect(api.inviteUser.mock.calls[0][0]).toMatchObject({
      email: 'b@example.com',
      target_role: 'client',
    });
  });

  it('says beside the invite offer when no invitation mail would leave', async () => {
    // Production with no mail server: the invitation is created and nothing is
    // sent. The form said nothing and the toast said "sent" (F-025).
    const offered = async (sendsMail: boolean | 'unknown') => {
      if (sendsMail === 'unknown') api.getInviteInfo.mockRejectedValue(new Error('offline'));
      else api.getInviteInfo.mockResolvedValue({ data: { valid_hours: 168, sends_mail: sendsMail } });
      const w = mountView({ can_share_external: true, offer_invite_on_external: true });
      await flushPromises();
      picker(w).vm.$emit('update:modelValue', { user_ids: [], group_ids: [], emails: ['a@example.com'] });
      await flushPromises();
      expect(w.find('[data-testid="invite-offer"]').exists()).toBe(true);
      const note = w.find('[data-testid="invite-offer-no-mail"]');
      w.unmount();
      return note;
    };
    const note = await offered(false);
    expect(note.exists()).toBe(true);
    expect(note.text()).toBe(en.share_create.invite.no_mail);
    expect((await offered(true)).exists()).toBe(false);
    expect((await offered('unknown')).exists()).toBe(false);
  });

  it('sends a preset as a duration from ready, and a typed time as exact', async () => {
    const w = mountView();
    await flushPromises();
    queueOneFile();
    picker(w).vm.$emit('update:modelValue', { user_ids: [5], group_ids: [], emails: [] });
    const expiry = w.findComponent(ExpiryPickerStub);
    expect(expiry.props('fromReady')).not.toBe(false);

    expiry.vm.$emit('update:relative', 3600);
    await flushPromises();
    await w.find('form').trigger('submit');
    await flushPromises();
    expect(api.createShare.mock.calls[0][0]).toMatchObject({
      expires_at: null,
      expires_in_sec: 3600,
    });

    api.createShare.mockClear();
    const again = mountView();
    await flushPromises();
    queueOneFile();
    picker(again).vm.$emit('update:modelValue', { user_ids: [5], group_ids: [], emails: [] });
    again.findComponent(ExpiryPickerStub).vm.$emit('update:relative', null);
    await flushPromises();
    await again.find('form').trigger('submit');
    await flushPromises();
    const payload = api.createShare.mock.calls[0][0];
    expect(payload.expires_in_sec).toBeNull();
    expect(typeof payload.expires_at).toBe('string');
  });
});

/* A client was asked what an employee is asked - an expiry (preset to 7 days)
 * and a download limit - so the client decided how long the company could get
 * at the files. The period is the admin's setting now; the form states it. */
describe('ShareCreate - a client sending to the company', () => {
  const kept = (w: ReturnType<typeof mountView>) => w.get('[data-testid="client-upload-kept"]').text();

  it('asks for neither an expiry nor a download limit, says how long it is kept, and sends neither', async () => {
    const w = mountView({ role: 'client', client_upload_retention_days: 30 });
    await flushPromises();
    expect(w.findComponent(ExpiryPickerStub).exists()).toBe(false);
    expect(w.find('.share-limit-field').exists()).toBe(false);
    expect(kept(w)).toBe('The company keeps your upload for 30 days. After that it is deleted here.');

    // Nothing waits for an expiry picker that is not there.
    queueOneFile();
    await flushPromises();
    expect(blockerText(w)).toBe('');
    await w.find('form').trigger('submit');
    await flushPromises();
    expect(api.createShare.mock.calls[0][0]).toMatchObject({
      kind: 'inbound',
      expires_at: null,
      expires_in_sec: null,
      download_limit: null,
    });
  });

  it('words one day, no end, and a server that names no period', () => {
    expect(kept(mountView({ role: 'client', client_upload_retention_days: 1 }))).toContain('for 1 day.');
    expect(kept(mountView({ role: 'client', client_upload_retention_days: 0 }))).toBe(
      en.share_create.client_kept_until_ended,
    );
    expect(kept(mountView({ role: 'client' }))).toContain('for 30 days.');
  });

  it('still asks an employee for both', async () => {
    const w = mountView();
    await flushPromises();
    expect(w.findComponent(ExpiryPickerStub).exists()).toBe(true);
    expect(w.find('.share-limit-field').exists()).toBe(true);
    expect(w.find('[data-testid="client-upload-kept"]').exists()).toBe(false);
  });
});

// The progress screen said a held share's link could be copied again "any
// time" from its page, which shows no link panel until the share is approved.
describe('ShareCreate - the progress screen of a held share', () => {
  it.each([
    ['pending_approval', true],
    ['active', false],
  ])('a share created %s is shown as held: %s', async (state, held) => {
    const link = { id: 'pl1', url: 'https://example.com/d/tok', created_at: '2026-06-01T00:00:00Z' };
    api.createShare.mockResolvedValue({ data: { id: 's1', state, public_link: link } });
    const w = mountView();
    await flushPromises();
    queueOneFile();
    picker(w).vm.$emit('update:modelValue', { user_ids: [5], group_ids: [], emails: [] });
    await flushPromises();
    await w.find('form').trigger('submit');
    await flushPromises();

    const progress = w.findComponent({ name: 'ShareUploadProgress' });
    expect(progress.props('publicLink')).toEqual(link);
    expect(progress.props('pendingApproval')).toBe(held);
  });
});

// Every upload refused (quota, maintenance, too large): the share was live and
// empty in its recipients' lists, with a preset expiry that never started, and
// the progress screen offered only "View share" / "Create another" (F2-05).
describe('ShareCreate - nothing arrived', () => {
  async function sendAndFail(states: string[]) {
    const w = mountView();
    await flushPromises();
    queueOneFile();
    picker(w).vm.$emit('update:modelValue', { user_ids: [5], group_ids: [], emails: [] });
    await flushPromises();
    await w.find('form').trigger('submit');
    await flushPromises();
    uploadItems.value = states.map((state, i) => ({ uid: `u${String(i)}`, file: { name: 'a.bin', size: 1 }, state }));
    await flushPromises();
    return w;
  }

  it('offers to discard the empty share, and discards it after a confirm', async () => {
    api.deleteShare.mockReset().mockResolvedValue({});
    const w = await sendAndFail(['error', 'error']);
    const progress = w.findComponent({ name: 'ShareUploadProgress' });
    expect(progress.props('nothingArrived')).toBe(true);

    const ui = useUiStore();
    vi.spyOn(ui, 'confirm').mockResolvedValue(true);
    (progress.vm as ComponentPublicInstance).$emit('discard');
    await flushPromises();
    expect(api.deleteShare).toHaveBeenCalledWith('s1');
    expect(ui.toasts.map((m) => m.text)).toContain(en.share_create.progress.discarded_toast);
    expect(w.find('form').exists()).toBe(true);
  });

  it('does not offer it once any file arrived', async () => {
    const w = await sendAndFail(['error', 'done']);
    expect(w.findComponent({ name: 'ShareUploadProgress' }).props('nothingArrived')).toBe(false);
  });
});
