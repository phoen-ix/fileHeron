import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent, h } from 'vue';

import de from '@/i18n/locales/de.json';
import en from '@/i18n/locales/en.json';

const SUMMARY = {
  locales: [
    { code: 'en', label: 'English' },
    { code: 'de', label: 'Deutsch' },
  ],
  groups: ['shares', 'security'],
  items: [
    { slug: 'share_created', group: 'shares', has_override: { en: false, de: false } },
    { slug: 'reset_password', group: 'security', has_override: { en: true, de: false } },
  ],
  placeholders: {
    share_created: [{ token: '[SENDER]', label: 'Sender', description: 'x', kind: 'text', required: false }],
    reset_password: [{ token: '[RESET_LINK]', label: 'Reset link', description: 'x', kind: 'url', required: true }],
  },
};

function detail(slug: string, locale: string, hasOverride = false) {
  return {
    data: {
      slug,
      group: slug === 'share_created' ? 'shares' : 'security',
      locale,
      has_override: hasOverride,
      subject: 'Built-in subject',
      body_html: hasOverride ? '<p>Custom body</p>' : '',
      default_subject: 'Built-in subject',
      default_body: 'Default body for [SENDER]',
      placeholders: SUMMARY.placeholders[slug as keyof typeof SUMMARY.placeholders],
    },
  };
}

const getEmailTemplates = vi.fn(async () => ({ data: SUMMARY }));
const getEmailTemplate = vi.fn(async (slug: string, locale: string) => {
  const ov = SUMMARY.items.find((i) => i.slug === slug)?.has_override as Record<string, boolean> | undefined;
  return detail(slug, locale, ov?.[locale] ?? false);
});
const updateEmailTemplate = vi.fn(async (slug: string, locale: string) => detail(slug, locale, true));
const resetEmailTemplate = vi.fn(async (slug: string, locale: string) => detail(slug, locale, false));
const previewEmailTemplate = vi.fn(async (_slug: string, _locale: string) => ({
  data: { subject: 'S', text: 'T', html: '<p>H</p>' },
}));
const testSendEmailTemplate = vi.fn(async (_slug: string, _locale: string) => ({
  data: { ok: true, sent_to: 'admin@x', error_class: null, error_message: null, smtp_code: null, hint: null },
}));

vi.mock('@/api/admin', () => ({
  getEmailTemplates: () => getEmailTemplates(),
  getEmailTemplate: (s: string, l: string) => getEmailTemplate(s, l),
  updateEmailTemplate: (s: string, l: string) => updateEmailTemplate(s, l),
  resetEmailTemplate: (s: string, l: string) => resetEmailTemplate(s, l),
  previewEmailTemplate: (s: string, l: string) => previewEmailTemplate(s, l),
  testSendEmailTemplate: (s: string, l: string) => testSendEmailTemplate(s, l),
}));

vi.mock('vue-router', () => ({ onBeforeRouteLeave: () => {} }));

const pushToast = vi.fn();
const confirm = vi.fn(async () => true);
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast, confirm }) }));

const RichTextEditorStub = defineComponent({
  name: 'RichTextEditor',
  props: ['modelValue', 'placeholders', 'disabled', 'ariaLabel'],
  emits: ['update:modelValue', 'ready'],
  setup(props, { emit, expose }) {
    expose({ insertText: vi.fn(), focus: vi.fn() });
    return () =>
      h('textarea', {
        class: 'md-stub',
        value: props.modelValue,
        onInput: (e: Event) => {
          emit('update:modelValue', (e.target as HTMLTextAreaElement).value);
        },
      });
  },
});

import AdminSettingsEmailTemplates from '@/views/AdminSettingsEmailTemplates.vue';

function makeWrapper(locale = 'en') {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale, fallbackLocale: 'en', messages: { en, de } });
  return mount(AdminSettingsEmailTemplates, {
    global: {
      plugins: [i18n],
      stubs: {
        RichTextEditor: RichTextEditorStub,
        AdminPageHeader: { template: '<header><slot name="title" /><slot /><slot name="actions" /></header>' },
      },
    },
  });
}

function btnByText(w: ReturnType<typeof makeWrapper>, text: string) {
  return w.findAll('button').find((b) => b.text().trim() === text)!;
}

describe('AdminSettingsEmailTemplates', () => {
  beforeEach(() => {
    getEmailTemplates.mockClear();
    getEmailTemplate.mockClear();
    updateEmailTemplate.mockClear();
    resetEmailTemplate.mockClear();
    previewEmailTemplate.mockClear();
    testSendEmailTemplate.mockClear();
    pushToast.mockClear();
  });

  it('loads the summary and renders groups, templates, locale tabs', async () => {
    const w = makeWrapper();
    await flushPromises();
    expect(getEmailTemplates).toHaveBeenCalled();
    expect(w.text()).toContain('Shares & files');
    expect(w.text()).toContain('Share created');
    expect(w.text()).toContain('English');
    expect(w.text()).toContain('Deutsch');
    // First template loaded; built-in → Default badge.
    expect(w.text()).toContain('Default');
  });

  // The server lists Deutsch first; an English UI opened on it.
  it.each(['en', 'de'])('opens on the UI language (%s), not the first one listed', async (ui) => {
    getEmailTemplates.mockResolvedValueOnce({ data: { ...SUMMARY, locales: [...SUMMARY.locales].reverse() } });
    const w = makeWrapper(ui);
    await flushPromises();
    expect(getEmailTemplate).toHaveBeenCalledWith('share_created', ui);
    expect(w.find('[role="tab"].active').text()).toBe(ui === 'en' ? 'English' : 'Deutsch');
  });

  // role="tab" announces aria-selected; it carried aria-pressed, a button's state.
  it('announces the active language tab as selected', async () => {
    const w = makeWrapper();
    await flushPromises();
    const tabs = w.findAll('[role="tab"]');
    expect(tabs.map((t) => t.attributes('aria-selected'))).toEqual(['true', 'false']);
    expect(tabs.every((t) => t.attributes('aria-pressed') === undefined)).toBe(true);
  });

  it('selecting a template fetches its detail', async () => {
    const w = makeWrapper();
    await flushPromises();
    getEmailTemplate.mockClear();
    await btnByText(w, 'Password reset').trigger('click');
    await flushPromises();
    expect(getEmailTemplate).toHaveBeenCalledWith('reset_password', 'en');
  });

  it('Save sends the current subject and body', async () => {
    const w = makeWrapper();
    await flushPromises();
    await w.find('input[type="text"]').setValue('Edited subject');
    await btnByText(w, 'Save').trigger('click');
    await flushPromises();
    expect(updateEmailTemplate).toHaveBeenCalledWith('share_created', 'en');
    expect(pushToast).toHaveBeenCalled();
  });

  // Subjects are logged and audited unmasked, so a one-time link placeholder in
  // one is refused (400 LINK_PLACEHOLDER_IN_SUBJECT, B4-06) - in the admin's
  // language, not the server's English.
  it('says in the admin language why a link cannot go in the subject', async () => {
    updateEmailTemplate.mockRejectedValueOnce({
      isAxiosError: true,
      response: {
        status: 400,
        data: {
          code: 'LINK_PLACEHOLDER_IN_SUBJECT',
          error: 'A one-time link cannot go in the subject; put it in the body.',
          details: { placeholders: ['[RESET_LINK]'] },
          request_id: 'r',
        },
      },
    });
    const w = makeWrapper('de');
    await flushPromises();
    await w.find('input[type="text"]').setValue('Ihr Link: [RESET_LINK]');
    await btnByText(w, de.common.save).trigger('click');
    await flushPromises();

    expect(updateEmailTemplate).toHaveBeenCalled();
    expect(w.get('[role="alert"]').text()).toBe(de.errors.LINK_PLACEHOLDER_IN_SUBJECT);
  });

  it('Preview renders the returned HTML in a sandboxed iframe', async () => {
    const w = makeWrapper();
    await flushPromises();
    await btnByText(w, 'Preview').trigger('click');
    await flushPromises();
    const frame = w.find('iframe.preview-frame');
    expect(frame.exists()).toBe(true);
    expect(frame.attributes('sandbox')).toBe('');
    expect(frame.attributes('srcdoc')).toContain('<p>H</p>');
  });

  it('Reset confirms then deletes the override', async () => {
    const w = makeWrapper();
    await flushPromises();
    // Move to the customized template so Reset is enabled.
    await btnByText(w, 'Password reset').trigger('click');
    await flushPromises();
    await btnByText(w, 'Reset to default').trigger('click');
    await flushPromises();
    expect(confirm).toHaveBeenCalled();
    expect(resetEmailTemplate).toHaveBeenCalledWith('reset_password', 'en');
  });

  // Click Password reset, then back on Share created before the first answer
  // is in: the slower answer must not become Share created's saved text, or a
  // Save writes it into the wrong template (audit 2026-12, F3-05).
  it('a slower answer for the previous pick never lands in the editor', async () => {
    const w = makeWrapper();
    await flushPromises();
    let releaseReset!: () => void;
    getEmailTemplate.mockImplementationOnce(
      (slug: string, locale: string) =>
        new Promise((res) => {
          releaseReset = () => {
            res({ data: { ...detail(slug, locale, true).data, subject: 'RESET SUBJECT' } });
          };
        }),
    );
    await btnByText(w, 'Password reset').trigger('click');
    await btnByText(w, 'Share created').trigger('click');
    await flushPromises();
    releaseReset();
    await flushPromises();

    expect((w.find('input[type="text"]').element as HTMLInputElement).value).toBe('Built-in subject');
    await w.find('input[type="text"]').setValue('Edited subject');
    await btnByText(w, 'Save').trigger('click');
    await flushPromises();
    expect(updateEmailTemplate.mock.calls).toEqual([['share_created', 'en']]);
  });

  it('a failed detail load leaves no editor holding the previous template', async () => {
    const w = makeWrapper();
    await flushPromises();
    getEmailTemplate.mockRejectedValueOnce(new Error('boom'));
    await btnByText(w, 'Password reset').trigger('click');
    await flushPromises();

    expect(w.find('[role="alert"]').exists()).toBe(true);
    expect(w.find('input[type="text"]').exists()).toBe(false);
    expect(btnByText(w, 'Save')).toBeUndefined();
  });
});
