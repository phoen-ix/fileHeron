/* The create-group form's Cancel only hid it: reopening showed the name that
 * had been refused, under the refusal (found 2026-11-21 while looking for
 * "the second time" defects after the recipient picker's). */
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { createI18n } from 'vue-i18n';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import en from '@/i18n/locales/en.json';

const api = vi.hoisted(() => ({ listGroups: vi.fn(), createGroup: vi.fn() }));
vi.mock('@/api/groups', () => ({
  listGroups: () => api.listGroups(),
  createGroup: (body: unknown) => api.createGroup(body),
}));
vi.mock('vue-router', () => ({ useRouter: () => ({ push: vi.fn() }) }));

import AdminGroups from '@/views/AdminGroups.vue';

async function mountPage() {
  setActivePinia(createPinia());
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  const w = mount(AdminGroups, {
    global: {
      plugins: [i18n],
      stubs: {
        AdminPageHeader: { template: '<header><slot name="actions" /></header>' },
        RouterLink: { template: '<a><slot /></a>' },
      },
    },
  });
  await flushPromises();
  return w;
}

beforeEach(() => {
  api.listGroups.mockReset().mockResolvedValue({ data: { items: [] } });
  api.createGroup.mockReset();
});

describe('AdminGroups create form', () => {
  const byText = (w: Awaited<ReturnType<typeof mountPage>>, text: string) =>
    w.findAll('button').find((b) => b.text().startsWith(text))!;

  it('opens clean after a refused name was cancelled', async () => {
    api.createGroup.mockRejectedValueOnce(
      Object.assign(new Error('GROUP_EXISTS'), {
        isAxiosError: true,
        response: { status: 409, data: { code: 'GROUP_EXISTS', error: 'A group has that name.' } },
      }),
    );
    const w = await mountPage();
    await byText(w, en.admin_groups.new_group).trigger('click');
    await w.find('.create-form input[type="text"]').setValue('Design');
    await w.find('.create-form').trigger('submit');
    await flushPromises();
    expect(w.find('.create-form [role="alert"]').exists()).toBe(true);

    await byText(w, en.common.cancel).trigger('click');
    await byText(w, en.admin_groups.new_group).trigger('click');
    expect(w.find('.create-form [role="alert"]').exists()).toBe(false);
    expect((w.find('.create-form input[type="text"]').element as HTMLInputElement).value).toBe('');
  });

  /* Whether a group's clients see each other's uploads is the admin's choice
   * per group, off unless made: sharing any group used to be enough, so one
   * broad group showed every client every other client's uploads. */
  it('creates a group closed unless the admin ticks that its members see uploads', async () => {
    api.createGroup.mockResolvedValue({ data: {} });
    const w = await mountPage();
    await byText(w, en.admin_groups.new_group).trigger('click');
    expect(w.text()).toContain(en.admin_groups.see_uploads_help);
    const box = w.get<HTMLInputElement>('[data-testid="group-see-uploads"]');
    expect(box.element.checked).toBe(false);
    await w.find('.create-form input[type="text"]').setValue('All clients');
    await w.find('.create-form').trigger('submit');
    await flushPromises();

    await byText(w, en.admin_groups.new_group).trigger('click');
    await w.find('.create-form input[type="text"]').setValue('Customer 167');
    await w.get('[data-testid="group-see-uploads"]').setValue(true);
    await w.find('.create-form').trigger('submit');
    await flushPromises();

    expect(api.createGroup.mock.calls.map((c) => c[0] as Record<string, unknown>)).toEqual([
      { name: 'All clients', description: null, members_see_uploads: false },
      { name: 'Customer 167', description: null, members_see_uploads: true },
    ]);
  });

  it('creates two groups in a row', async () => {
    api.createGroup.mockResolvedValue({ data: {} });
    const w = await mountPage();
    for (const name of ['Design', 'Legal']) {
      await byText(w, en.admin_groups.new_group).trigger('click');
      await w.find('.create-form input[type="text"]').setValue(name);
      await w.find('.create-form').trigger('submit');
      await flushPromises();
    }
    expect(api.createGroup.mock.calls.map((c) => (c[0] as { name: string }).name)).toEqual(['Design', 'Legal']);
  });
});

describe('AdminGroups with many groups', () => {
  const group = (i: number) => ({
    id: i,
    name: `Kunde ${String(i).padStart(3, '0')}`,
    description: i === 7 ? 'Steuerberatung Huber' : null,
    members_see_uploads: false,
    member_count: 3,
    created_at: '2026-12-01T10:00:00',
  });

  it('shows one page at a time, and a search finds a group by name or description', async () => {
    // All 504 groups of a mid-sized install stood in one table, with no way
    // to find one (promotion analysis F-020).
    api.listGroups.mockResolvedValue({ data: { items: Array.from({ length: 120 }, (_, i) => group(i + 1)) } });
    const w = await mountPage();
    expect(w.findAll('tbody tr')).toHaveLength(50);
    expect(w.find('[data-testid="group-count"]').text()).toBe('120 of 120 groups');
    expect(w.text()).toContain('page 1 of 3');

    const search = w.find('input[type="search"]');
    await search.setValue('kunde 11');
    // 110 to 119: by name, whatever the capitals.
    expect(w.findAll('tbody tr')).toHaveLength(10);
    expect(w.find('[data-testid="group-count"]').text()).toBe('10 of 120 groups');
    expect(w.text()).not.toContain('page 1 of');

    await search.setValue('huber');
    expect(w.findAll('tbody tr').map((r) => r.find('.row-name').text())).toEqual(['Kunde 007']);

    await search.setValue('no such group');
    expect(w.find('table').exists()).toBe(false);
    expect(w.text()).toContain('No group matches that search.');
  });

  it('goes back to the first page when the search changes', async () => {
    api.listGroups.mockResolvedValue({ data: { items: Array.from({ length: 120 }, (_, i) => group(i + 1)) } });
    const w = await mountPage();
    const next = w.findAll('button').find((b) => b.text().startsWith('next'));
    expect(next).toBeDefined();
    await next?.trigger('click');
    expect(w.find('tbody tr .row-name').text()).toBe('Kunde 051');
    await w.find('input[type="search"]').setValue('kunde 0');
    expect(w.find('tbody tr .row-name').text()).toBe('Kunde 001');
  });
});
