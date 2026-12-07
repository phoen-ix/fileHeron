/* The Sent / Received list state. Its loader is usePaginatedList's: every
 * filter change goes back to page 1 with ONE request - the list kept its own
 * loader and `page = 1; load()`, which past page 1 sent two (audit 2026-12,
 * F1-11 / F2-19). */
import { flushPromises, mount } from '@vue/test-utils';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { defineComponent } from 'vue';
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
import { searchUsers } from '@/api/users';
import { useShareListState } from '@/composables/useShareListState';

const listSharesMock = vi.mocked(listShares);

function setup(box: 'outbox' | 'inbox' = 'outbox') {
  let state!: ReturnType<typeof useShareListState>;
  const Host = defineComponent({
    setup() {
      state = useShareListState(box);
      return () => null;
    },
  });
  const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } });
  mount(Host, { global: { plugins: [i18n] } });
  return { state };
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

describe('useShareListState filter changes', () => {
  const alice = { user_id: 1, display_name: 'Alice', email: 'a@x.test', role: 'employee' };
  const group = { id: 7, name: 'Project A', is_company_inbox: false };
  type State = ReturnType<typeof setup>['state'];

  beforeEach(() => {
    vi.mocked(searchUsers).mockResolvedValue({ data: { items: [] } } as never);
    vi.mocked(listRecipientTargetGroups).mockResolvedValue({ data: { items: [group] } } as never);
  });

  it.each<[string, (s: State) => void]>([
    ['the state filter', (s) => (s.stateFilter.value = 'expired')],
    ['a subject search', (s) => (s.subjectQuery.value = 'q4')],
    [
      'a re-sort',
      (s) => {
        s.sort.toggle('subject');
      },
    ],
    [
      'picking a person',
      (s) => {
        s.pickUser(alice as never);
      },
    ],
    [
      'picking a group',
      (s) => {
        s.partyGroup.value = group as never;
        s.pickGroup();
      },
    ],
    ['the party kind', (s) => (s.partyKind.value = 'group')],
    [
      'clearing the party',
      (s) => {
        s.clearParty();
      },
    ],
  ])('%s on page 3 goes back to page 1 with one request', async (_what, change) => {
    listSharesMock.mockResolvedValue({ data: { items: [], total: 500 } } as never);
    const { state } = setup();
    state.page.value = 3;
    await settle();
    listSharesMock.mockClear();

    change(state);
    await settle();
    expect(state.page.value).toBe(1);
    expect(listSharesMock).toHaveBeenCalledTimes(1);
    expect(listSharesMock.mock.calls[0]?.[0]).toMatchObject({ box: 'outbox', page: 1 });
  });

  it('typing over a picked name drops that filter with one request', async () => {
    listSharesMock.mockResolvedValue({ data: { items: [], total: 500 } } as never);
    const { state } = setup();
    state.partyKind.value = 'user';
    await settle();
    state.pickUser(alice as never);
    await settle();
    state.page.value = 3;
    await settle();
    expect(listSharesMock.mock.calls.at(-1)?.[0]).toMatchObject({ page: 3, recipient_user_id: 1 });
    listSharesMock.mockClear();

    state.userQuery.value = 'Bob';
    await settle();
    expect(listSharesMock).toHaveBeenCalledTimes(1);
    expect(listSharesMock.mock.calls[0]?.[0]).not.toHaveProperty('recipient_user_id');
  });

  it('a page past the end after a bulk expiry goes back to the last page', async () => {
    listSharesMock.mockResolvedValue({ data: { items: [], total: 120 } } as never);
    const { state } = setup();
    state.page.value = 4;
    await settle();
    expect(state.page.value).toBe(3);
    expect(listSharesMock.mock.calls.at(-1)?.[0]).toMatchObject({ page: 3 });
  });

  it('sends the person and the group under the names each box filters by', async () => {
    const sent = setup('outbox').state;
    sent.partyKind.value = 'user';
    await settle();
    sent.pickUser(alice as never);
    await settle();
    expect(listSharesMock.mock.calls.at(-1)?.[0]).toMatchObject({ box: 'outbox', recipient_user_id: 1 });

    const received = setup('inbox').state;
    received.partyKind.value = 'group';
    await settle();
    received.partyGroup.value = group as never;
    received.pickGroup();
    await settle();
    expect(listSharesMock.mock.calls.at(-1)?.[0]).toMatchObject({ box: 'inbox', via_group_id: 7 });
  });
});

describe('useShareListState user filter', () => {
  const alice = { user_id: 1, display_name: 'Alice', email: 'a@x.test', role: 'employee' };

  it('does not reopen the suggestions after a pick', async () => {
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
    vi.mocked(searchUsers).mockResolvedValue({ data: { items: [] } } as never);
    const { state } = setup();
    state.pickUser(alice as never);
    await settle();
    state.userQuery.value = 'Bob';
    await settle();
    expect(state.partyUser.value).toBeNull();
  });

  it('keeps the answer to the newest query', async () => {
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
    const sent = setup('outbox').state;
    await settle();
    sent.partyKind.value = 'group';
    await settle();
    expect(sent.myGroups.value.map((g) => g.name)).toEqual(['Project A', 'Front desk']);

    const received = setup('inbox').state;
    await settle();
    expect(received.myGroups.value).toEqual([]);
    received.partyKind.value = 'group';
    await settle();
    expect(received.myGroups.value.map((g) => g.name)).toEqual(['Project A']);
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
    state.setGroupSelection(['a', 'b', 'c'], true);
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
