/* components/admin/GroupChecks.vue: which groups a rule applies to. A handful
 * are checkboxes; with many, the policy pages printed every group so that a
 * few could be ticked - 500 names between the page's settings (promotion
 * analysis F-020). */
import { mount } from '@vue/test-utils';
import { createI18n } from 'vue-i18n';
import { describe, expect, it } from 'vitest';

import en from '@/i18n/locales/en.json';

import GroupChecks from '@/components/admin/GroupChecks.vue';

const groups = (n: number) =>
  Array.from({ length: n }, (_, i) => ({ id: i + 1, name: `team-${String(i + 1).padStart(3, '0')}` }));

function mountChecks(n: number, selectedIds: number[] = []) {
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  return mount(GroupChecks, { props: { groups: groups(n), selectedIds }, global: { plugins: [i18n] } });
}

describe('GroupChecks', () => {
  it('lists a handful of groups as checkboxes', async () => {
    const w = mountChecks(12, [2]);
    const boxes = w.findAll('.group-check input[type="checkbox"]');
    expect(boxes).toHaveLength(12);
    expect((boxes[1].element as HTMLInputElement).checked).toBe(true);
    await boxes[4].setValue(true);
    expect(w.emitted('toggle')).toEqual([[{ id: 5, name: 'team-005' }]]);
    expect(w.find('[data-testid="group-pick"]').exists()).toBe(false);
  });

  it('with many groups shows only the chosen ones, and a search that adds', async () => {
    const w = mountChecks(500, [3, 250]);
    expect(w.findAll('input[type="checkbox"]')).toHaveLength(0);
    expect(w.findAll('.picked-row').map((r) => r.find('.group-name').text())).toEqual(['team-003', 'team-250']);
    // Nothing is offered until something is typed.
    expect(w.findAll('.group-suggest')).toHaveLength(0);

    const search = w.find('input[type="search"]');
    expect(search.attributes('placeholder')).toBe('Search 500 groups by name …');
    await search.setValue('team-25');
    // team-250 to team-259, minus the one already chosen: nine match, eight are offered.
    expect(w.findAll('.group-suggest')).toHaveLength(8);
    expect(w.text()).toContain('1 more match. Type more of the name.');
    expect(w.findAll('.group-suggest').map((b) => b.text())).not.toContain('team-250');

    await w.findAll('.group-suggest')[0].trigger('click');
    expect(w.emitted('toggle')).toEqual([[{ id: 251, name: 'team-251' }]]);
    // The field is empty again for the next group.
    expect((search.element as HTMLInputElement).value).toBe('');
  });

  it('removes a chosen group, and says when nothing is chosen or matches', async () => {
    const w = mountChecks(40, [9]);
    await w.find('.picked-row button').trigger('click');
    expect(w.emitted('toggle')).toEqual([[{ id: 9, name: 'team-009' }]]);

    const none = mountChecks(40);
    expect(none.text()).toContain('No group chosen.');
    await none.find('input[type="search"]').setValue('zzz');
    expect(none.text()).toContain('No group with that name.');
  });
});
