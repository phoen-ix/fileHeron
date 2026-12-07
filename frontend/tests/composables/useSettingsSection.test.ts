/* The load → edit → save skeleton the admin settings sections share. */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { defineComponent, h, ref } from 'vue';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const pushToast = vi.fn();
vi.mock('@/stores/ui', () => ({ useUiStore: () => ({ pushToast, confirm: vi.fn() }) }));

import { useSettingsSection } from '@/composables/useSettingsSection';

function mountWith(load: () => Promise<{ data: { enabled: boolean } }>, save = load) {
  setActivePinia(createPinia());
  const i18n = createI18n({
    legacy: false,
    locale: 'en',
    messages: { en: { saved: 'Saved it' } },
  });
  const enabled = ref(false);
  const afterSave = vi.fn();
  const Host = defineComponent({
    setup() {
      const section = useSettingsSection({
        load,
        save: () => save(),
        apply: (data) => {
          enabled.value = data.enabled;
        },
        afterSave,
        savedToastKey: 'saved',
      });
      return () =>
        h('div', [
          h('span', { 'data-testid': 'state' }, section.loading.value ? 'loading' : 'ready'),
          h('span', { 'data-testid': 'error' }, section.errorMsg.value ?? ''),
          h('span', { 'data-testid': 'load-error' }, section.loadError.value ?? ''),
          h('button', { 'data-testid': 'save', onClick: section.onSave }, 'save'),
        ]);
    },
  });
  const w = mount(Host, { global: { plugins: [i18n] } });
  return { w, enabled, afterSave };
}

describe('useSettingsSection', () => {
  beforeEach(() => pushToast.mockReset());

  it('loads on mount, applies the response and clears loading', async () => {
    const { w, enabled } = mountWith(async () => ({ data: { enabled: true } }));
    expect(w.get('[data-testid="state"]').text()).toBe('loading');
    await flushPromises();
    expect(w.get('[data-testid="state"]').text()).toBe('ready');
    expect(enabled.value).toBe(true);
  });

  it('a save applies the stored values, runs afterSave and toasts once', async () => {
    const save = vi.fn(async () => ({ data: { enabled: false } }));
    const { w, enabled, afterSave } = mountWith(async () => ({ data: { enabled: true } }), save);
    await flushPromises();
    await w.get('[data-testid="save"]').trigger('click');
    await flushPromises();
    expect(save).toHaveBeenCalledTimes(1);
    expect(enabled.value).toBe(false);
    expect(afterSave).toHaveBeenCalledTimes(1);
    expect(pushToast).toHaveBeenCalledWith('Saved it', 'success');
    expect(w.get('[data-testid="error"]').text()).toBe('');
  });

  // A failed GET is not data: the form's defaults were saveable, and a Save
  // wrote them over the real settings (audit 2026-12, F3-04).
  it('a failing load lands in loadError, and Save sends nothing', async () => {
    const save = vi.fn(() => Promise.resolve({ data: { enabled: false } }));
    const { w } = mountWith(async () => {
      throw new Error('nope');
    }, save);
    await flushPromises();
    expect(w.get('[data-testid="state"]').text()).toBe('ready');
    expect(w.get('[data-testid="load-error"]').text()).not.toBe('');
    expect(w.get('[data-testid="error"]').text()).toBe('');
    await w.get('[data-testid="save"]').trigger('click');
    await flushPromises();
    expect(save).not.toHaveBeenCalled();
    expect(pushToast).not.toHaveBeenCalled();
  });

  it('a failing save lands in errorMsg and never toasts', async () => {
    const { w } = mountWith(
      () => Promise.resolve({ data: { enabled: true } }),
      () => Promise.reject(new Error('nope')),
    );
    await flushPromises();
    await w.get('[data-testid="save"]').trigger('click');
    await flushPromises();
    expect(w.get('[data-testid="error"]').text()).not.toBe('');
    expect(w.get('[data-testid="load-error"]').text()).toBe('');
    expect(pushToast).not.toHaveBeenCalled();
  });
});

/* Eleven admin pages still hand-rolled this lifecycle after the composable
 * existed, and the copies had drifted (where the error rendered, whether Save
 * waited for a load) - audit 2026-12, F3-11. A page keeps its own `saving`
 * only when its save does not fit the load → save → apply → toast shape; a
 * page that moves onto the composable leaves this list. */
const OWN_LIFECYCLE: Record<string, string> = {
  '/src/views/AdminSettingsEmail.vue':
    'the save re-reads the settings and focuses the password field on MAIL_PASSWORD_REQUIRED',
  '/src/views/AdminSettingsImap.vue': 'a save the server refuses can be re-sent through the step-up dialog',
  '/src/views/AdminSettingsSSOEdit.vue': 'one form creates or updates a provider, from presets, and deletes it',
  '/src/views/AdminSettingsEncryption.vue': 'the switch is saved through the step-up dialog',
  '/src/views/AdminSettingsLegal.vue': 'a failed save is a toast over the editors, not a notice in a form',
  '/src/views/AdminSettingsEmailTemplates.vue': 'one editor saves and resets many templates',
  '/src/views/AdminUserDetail.vue': 'an account page with several edits, not a settings form',
  '/src/components/admin/AutoUpdateSection.vue':
    'the save may need the step-up password, whose error shows in the dialog',
  '/src/components/admin/SiteUrlSection.vue':
    'a refused address says why (a 422 has no code), and Revert is a second write',
  '/src/components/admin/TunableFields.vue': 'it sends only the changed keys, and nothing when none changed',
};

describe('the admin pages that keep their own load/save lifecycle', () => {
  const sources = import.meta.glob<string>(['/src/views/Admin*.vue', '/src/components/admin/*.vue'], {
    query: '?raw',
    import: 'default',
    eager: true,
  });

  it('are only the ones the composable does not fit', () => {
    const own = Object.entries(sources)
      .filter(([, text]) => /\bconst saving = ref\(/.test(text))
      .map(([path]) => path)
      .sort();
    expect(own).toEqual(Object.keys(OWN_LIFECYCLE).sort());
  });
});
