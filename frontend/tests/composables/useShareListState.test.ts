/* Switching between outbox and inbox resets every filter at once. Each filter
 * has its own watcher that reloads the list, so one navigation used to fire
 * four to six requests, all but the last discarded by the sequence guard.
 * The `resetting` flag collapses them into exactly one. */
import { flushPromises, mount } from '@vue/test-utils';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { computed, defineComponent, ref } from 'vue';
import { createI18n } from 'vue-i18n';

import en from '@/i18n/locales/en.json';

vi.mock('@/api/shares', () => ({ listShares: vi.fn() }));
vi.mock('@/api/groups', () => ({
  listGroups: vi.fn(),
  listMyGroups: vi.fn(),
  listRecipientTargetGroups: vi.fn(),
}));
vi.mock('@/api/users', () => ({ searchUsers: vi.fn() }));

import { listGroups, listMyGroups, listRecipientTargetGroups } from '@/api/groups';
import { listShares } from '@/api/shares';
import { useShareListState } from '@/composables/useShareListState';

const listSharesMock = vi.mocked(listShares);

function setup() {
  const box = ref<'outbox' | 'inbox'>('outbox');
  let state!: ReturnType<typeof useShareListState>;
  const Host = defineComponent({
    setup() {
      state = useShareListState(computed(() => box.value));
      return () => null;
    },
  });
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  mount(Host, { global: { plugins: [i18n] } });
  return { box, state };
}

// The subject search is debounced by 250ms; wait it out with the real clock
// (fake timers would also freeze flushPromises' scheduler).
async function settle() {
  await flushPromises();
  await new Promise((resolve) => setTimeout(resolve, 300));
  await flushPromises();
}

beforeEach(() => {
  listSharesMock.mockReset();
  listSharesMock.mockResolvedValue({ data: { items: [], total: 0 } } as never);
});

describe('useShareListState box switch', () => {
  it('reloads exactly once and resets every filter', async () => {
    const { box, state } = setup();

    // Dirty every filter that has a reloading watcher, so each would fire on
    // the reset without the guard.
    state.stateFilter.value = 'expired';
    state.partyKind.value = 'user';
    state.sort.toggle('subject');
    state.page.value = 2;
    state.subjectQuery.value = 'quarterly';
    await settle();
    expect(listSharesMock.mock.calls.length).toBeGreaterThan(0);

    listSharesMock.mockClear();
    box.value = 'inbox';
    await settle();

    expect(listSharesMock).toHaveBeenCalledTimes(1);
    expect(listSharesMock.mock.calls[0]?.[0]).toMatchObject({
      box: 'inbox',
      page: 1,
      state: ['active'],
      sort: 'created_at',
      direction: 'desc',
    });
    expect(listSharesMock.mock.calls[0]?.[0]).not.toHaveProperty('q');
    expect(state.stateFilter.value).toBe('active');
    expect(state.partyKind.value).toBe('any');
    expect(state.page.value).toBe(1);
    expect(state.subjectQuery.value).toBe('');
  });

  it('drops the guard afterwards, so ordinary filter changes still reload', async () => {
    const { box, state } = setup();
    box.value = 'inbox';
    await settle();

    listSharesMock.mockClear();
    state.stateFilter.value = 'expired';
    await settle();
    expect(listSharesMock).toHaveBeenCalledTimes(1);

    listSharesMock.mockClear();
    state.clearParty();
    await settle();
    expect(listSharesMock).toHaveBeenCalledTimes(1);
  });
});

describe('useShareListState user filter', () => {
  const alice = { user_id: 1, display_name: 'Alice', email: 'a@x.test', role: 'employee' };

  it('does not reopen the suggestions after a pick', async () => {
    const { searchUsers } = await import('@/api/users');
    vi.mocked(searchUsers).mockResolvedValue({ data: { items: [alice] } } as never);
    const { state } = setup();
    state.pickUser(alice as never);
    await settle();
    expect(state.userSuggestions.value).toEqual([]);
    expect(vi.mocked(searchUsers)).not.toHaveBeenCalledWith('Alice');
  });

  // The watcher returned early for a picked name BEFORE bumping the sequence,
  // so the guard never saw the pick and a search still in flight refilled the
  // list the pick had just emptied.
  it('drops a search answer that arrives after a pick', async () => {
    const { searchUsers } = await import('@/api/users');
    let release!: (v: unknown) => void;
    vi.mocked(searchUsers).mockImplementation(() => new Promise((res) => (release = res)) as never);
    const { state } = setup();
    state.userQuery.value = 'ali';
    await new Promise((r) => setTimeout(r, 250));
    state.pickUser(alice as never);
    await flushPromises();
    release({ data: { items: [alice] } });
    await flushPromises();
    expect(state.userSuggestions.value).toEqual([]);
  });

  it('drops a stale pick when the text changes', async () => {
    const { searchUsers } = await import('@/api/users');
    vi.mocked(searchUsers).mockResolvedValue({ data: { items: [] } } as never);
    const { state } = setup();
    state.pickUser(alice as never);
    await settle();
    state.userQuery.value = 'Bob';
    await settle();
    expect(state.partyUser.value).toBeNull();
  });

  it('keeps the answer to the newest query', async () => {
    const { searchUsers } = await import('@/api/users');
    const resolvers: ((v: unknown) => void)[] = [];
    vi.mocked(searchUsers).mockImplementation(() => new Promise((res) => resolvers.push(res)) as never);
    const { state } = setup();
    state.userQuery.value = 'ann';
    await new Promise((r) => setTimeout(r, 250));
    state.userQuery.value = 'annabelle';
    await new Promise((r) => setTimeout(r, 250));
    // The newer search answers first, then the stale one arrives.
    resolvers[1]({ data: { items: [{ ...alice, display_name: 'Annabelle' }] } });
    await flushPromises();
    resolvers[0]({ data: { items: [alice, { ...alice, user_id: 2, display_name: 'Anna' }] } });
    await flushPromises();
    expect(state.userSuggestions.value.map((u) => u.display_name)).toEqual(['Annabelle']);
  });
});

describe('useShareListState filtersActive', () => {
  it('is false on a fresh list, whose default state filter is "active"', () => {
    // The view tested `stateFilter` for truthiness; 'active' is truthy, so
    // "Clear filters" showed on every visit and clicking it only reloaded.
    const { state } = setup();
    expect(state.filtersActive.value).toBe(false);
    state.stateFilter.value = 'expired';
    expect(state.filtersActive.value).toBe(true);
    state.clearAllFilters();
    expect(state.filtersActive.value).toBe(false);
  });
});

// The group filter loaded `GET /api/groups`, the ADMIN's list of every group:
// 403 for an employee or a client, swallowed, so their filter offered nothing;
// and an admin was offered groups the Received filter then answers nothing
// for, because the server narrows "via group" to the viewer's own groups
// (found by the visibility audit, 2026-11-22).
describe('useShareListState group filter', () => {
  const group = (id: number, name: string) => ({ id, name, is_company_inbox: false });

  beforeEach(() => {
    vi.mocked(listGroups).mockReset().mockRejectedValue(new Error('403: admins only'));
    vi.mocked(listMyGroups)
      .mockReset()
      .mockResolvedValue({ data: { items: [group(1, 'Project A')] } } as never);
    vi.mocked(listRecipientTargetGroups)
      .mockReset()
      .mockResolvedValue({
        data: { items: [group(1, 'Project A'), group(2, 'Front desk')] },
      } as never);
  });

  it('offers the groups I may address on Sent, and the groups I am in on Received', async () => {
    const { box, state } = setup();
    await settle();

    state.partyKind.value = 'group';
    await settle();
    expect(state.myGroups.value.map((g) => g.name)).toEqual(['Project A', 'Front desk']);

    box.value = 'inbox';
    await settle();
    expect(state.myGroups.value).toEqual([]);
    state.partyKind.value = 'group';
    await settle();
    expect(state.myGroups.value.map((g) => g.name)).toEqual(['Project A']);
    expect(listGroups).not.toHaveBeenCalled();
  });
});

describe('useShareListState selection and order', () => {
  const row = (id: string) => ({ id, state: 'active', recipients: [] });

  it.each([
    ['a subject search', (state: ReturnType<typeof setup>['state']) => (state.subjectQuery.value = 'q4')],
    [
      'a re-sort',
      (state: ReturnType<typeof setup>['state']) => {
        state.sort.toggle('subject');
      },
    ],
  ])('%s drops the selection, so no ghost rows are counted', async (_what, change) => {
    listSharesMock.mockResolvedValue({ data: { items: [row('a'), row('b'), row('c')], total: 3 } } as never);
    const { state } = setup();
    await state.load();
    await settle();
    state.selectAllActive();
    expect(state.selectedCount.value).toBe(3);

    listSharesMock.mockResolvedValue({ data: { items: [row('a')], total: 1 } } as never);
    change(state);
    await settle();
    expect(state.selectedCount.value).toBe(0);
  });

  it('a re-sort starts again at page 1', async () => {
    listSharesMock.mockResolvedValue({ data: { items: [], total: 500 } } as never);
    const { state } = setup();
    state.page.value = 3;
    await settle();
    listSharesMock.mockClear();

    state.sort.toggle('subject');
    await settle();
    expect(state.page.value).toBe(1);
    expect(listSharesMock.mock.calls.at(-1)?.[0]).toMatchObject({ page: 1, sort: 'subject' });
  });
});
