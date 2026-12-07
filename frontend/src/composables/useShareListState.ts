import { computed, onScopeDispose, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';

import { listMyGroups, listRecipientTargetGroups } from '@/api/groups';
import { listShares } from '@/api/shares';
import { searchUsers } from '@/api/users';
import { usePaginatedList } from '@/composables/usePaginatedList';
import { useSuggestions } from '@/composables/useSuggestions';
import { useTableSort } from '@/composables/useTableSort';
import type { GroupResponse, ShareListItem, ShareState, UserSearchItem } from '@/types/api';

type GroupBy = 'none' | 'recipient_user' | 'recipient_group' | 'sender' | 'via_group';

interface RenderGroup {
  key: string;
  label: string;
  items: ShareListItem[];
}

/** The state filter the list opens with and "Clear filters" returns to. */
const DEFAULT_STATE_FILTER: ShareState = 'active';

/** One list - Sent or Received - for the life of the view. /outbox and /inbox
 *  are separate routes and App.vue keys its view on the path, so switching
 *  mounts a new instance; nothing switches the box of a live one. */
export function useShareListState(box: 'outbox' | 'inbox') {
  const { t } = useI18n();

  // Default to 'active' so the list opens with only usable shares; the
  // dropdown still has "All states" for opt-in.
  const stateFilter = ref<ShareState | ''>(DEFAULT_STATE_FILTER);
  const partyKind = ref<'any' | 'user' | 'group'>('any');
  const partyUser = ref<UserSearchItem | null>(null);
  const partyGroup = ref<GroupResponse | null>(null);
  const userQuery = ref('');
  const userSearch = useSuggestions((q: string) => searchUsers(q).then((r) => r.data.items), {
    minLength: 2,
  });
  const userSuggestions = userSearch.results;
  const myGroups = ref<GroupResponse[]>([]);

  // Free-text subject search. The backend already filters
  // Share.subject ILIKE %q% (services/share.py); this just feeds it.
  const subjectQuery = ref('');

  const groupBy = ref<GroupBy>('none');
  const sort = useTableSort({ defaultBy: 'created_at', defaultDir: 'desc' });

  // The loader, its out-of-order guard and its page watcher are the shared
  // ones: this list kept its own copy, and with it the `page = 1; load()`
  // idiom that sent two GET /api/shares per filter change past page 1.
  const { items, total, page, pageSize, loading, errorMsg, load, resetAndLoad } = usePaginatedList<ShareListItem>(
    async ({ page: p, pageSize: size }) => {
      const params: Parameters<typeof listShares>[0] = {
        box,
        page: p,
        page_size: size,
        sort: sort.sortBy.value,
        direction: sort.sortDir.value,
      };
      if (stateFilter.value) params.state = [stateFilter.value];
      if (subjectQuery.value.trim()) params.q = subjectQuery.value.trim();
      const user = partyKind.value === 'user' ? partyUser.value : null;
      const group = partyKind.value === 'group' ? partyGroup.value : null;
      if (box === 'outbox') {
        if (user) params.recipient_user_id = user.user_id;
        else if (group) params.recipient_group_id = group.id;
      } else {
        if (user) params.sender_user_id = user.user_id;
        else if (group) params.via_group_id = group.id;
      }
      const { data } = await listShares(params);
      return data;
    },
    {
      // Bulk-expiring the last rows of the last page (or a filter that empties
      // it) can leave us on an out-of-range page with total > 0 and no Pager
      // to get back. Clamp to the last valid page; the page watcher reloads.
      onLoaded: (data) => {
        const maxPage = Math.max(1, Math.ceil((data.total ?? 0) / pageSize.value));
        if (data.total && page.value > maxPage) page.value = maxPage;
      },
    },
  );

  // Outbox-only bulk selection. Keeps it co-located with the rest of
  // the list state so the view stays a thin shell.
  const selectedIds = ref<Set<string>>(new Set());
  const selectedCount = computed(() => selectedIds.value.size);
  function isSelected(id: string): boolean {
    return selectedIds.value.has(id);
  }
  function toggleSelected(id: string) {
    const next = new Set(selectedIds.value);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    selectedIds.value = next;
  }
  function clearSelection() {
    selectedIds.value = new Set();
  }

  /** Select (or clear) exactly the active shares in ONE group.
   *
   * A grouped list gives every group header its own checkbox, and it used to
   * select every active share on the page - so ticking "the three shares to
   * this contractor" selected all forty, and the action behind the bulk bar
   * unlinks bytes from disk (audit #2). */
  function setGroupSelection(ids: string[], selected: boolean) {
    const next = new Set(selectedIds.value);
    for (const id of ids) {
      if (selected) next.add(id);
      else next.delete(id);
    }
    selectedIds.value = next;
  }

  watch(userQuery, () => {
    // pickUser writes the picked name into the box; that must not search for
    // it again - it re-opened the suggestion list right after every pick.
    if (partyUser.value && partyUser.value.display_name === userQuery.value) return;
    // The text no longer names the picked user, so the filter is stale: the box
    // said "Bob" while the list stayed filtered to Alice. Same rule
    // AdminApiTokens.vue applies to its owner picker.
    if (partyUser.value) {
      partyUser.value = null;
      resetAndLoad();
    }
    userSearch.search(userQuery.value);
  });

  let subjectSearchTimer: ReturnType<typeof setTimeout> | null = null;
  watch(subjectQuery, () => {
    if (subjectSearchTimer) clearTimeout(subjectSearchTimer);
    subjectSearchTimer = setTimeout(resetAndLoad, 250);
  });

  // A keystroke followed by leaving the page must not fire a search or a
  // reload against a list that no longer exists.
  onScopeDispose(() => {
    if (subjectSearchTimer) clearTimeout(subjectSearchTimer);
  });

  function pickUser(u: UserSearchItem) {
    partyUser.value = u;
    partyGroup.value = null;
    userQuery.value = u.display_name;
    // Also drops an answer still in flight, which refilled the list.
    userSearch.clear();
    resetAndLoad();
  }

  function clearParty() {
    partyKind.value = 'any';
    partyUser.value = null;
    partyGroup.value = null;
    userQuery.value = '';
    userSearch.clear();
    resetAndLoad();
  }

  // Whether anything differs from what the list opens with. The view tested
  // `stateFilter` for truthiness, and the default 'active' is truthy, so
  // "Clear filters" showed on every visit and clicking it only reloaded.
  const filtersActive = computed(
    () => partyKind.value !== 'any' || stateFilter.value !== DEFAULT_STATE_FILTER || subjectQuery.value !== '',
  );

  function clearAllFilters() {
    stateFilter.value = DEFAULT_STATE_FILTER;
    subjectQuery.value = '';
    clearParty();
  }

  function pickGroup() {
    resetAndLoad();
  }

  watch(partyKind, async () => {
    partyUser.value = null;
    partyGroup.value = null;
    userQuery.value = '';
    if (partyKind.value === 'group' && myGroups.value.length === 0) {
      // Received narrows "via group" to the groups the viewer is IN (the server
      // answers nothing for any other); Sent filters by a group the share was
      // addressed to, so the groups the viewer may address. This loaded the
      // admin's list of every group: 403 for everyone else, swallowed here, so
      // the filter offered an employee or a client nothing at all.
      try {
        const { data } = await (box === 'inbox' ? listMyGroups() : listRecipientTargetGroups());
        myGroups.value = data.items;
      } catch {
        /* leave empty */
      }
    }
    resetAndLoad();
  });

  watch(stateFilter, resetAndLoad);

  // A new order starts at page 1, like every usePaginatedList list: page 3 of
  // the new order skipped rows the user never saw on pages 1-2.
  watch([sort.sortBy, sort.sortDir], resetAndLoad);

  watch([page, stateFilter, partyKind, partyUser, partyGroup, subjectQuery, sort.sortBy, sort.sortDir], () => {
    // Selection IDs from a different page / filter would survive into
    // the new view as ghosts. Reset on any boundary change - the subject
    // search and a re-sort too: the bar said "3 selected" with one row
    // visible, and the bulk action ended only the visible one.
    clearSelection();
  });

  // ---- group rendering -----------------------------------------------------

  const groupedItems = computed<RenderGroup[]>(() => {
    if (groupBy.value === 'none') {
      return [{ key: 'all', label: '', items: items.value }];
    }
    const map = new Map<string, RenderGroup>();
    for (const item of items.value) {
      const keys = collectGroupKeys(item);
      for (const k of keys) {
        const existing = map.get(k.key);
        if (existing) {
          existing.items.push(item);
        } else {
          map.set(k.key, { key: k.key, label: k.label, items: [item] });
        }
      }
    }
    return [...map.values()].sort((a, b) => a.label.localeCompare(b.label));
  });

  function collectGroupKeys(item: ShareListItem): { key: string; label: string }[] {
    if (groupBy.value === 'sender' && item.sender) {
      return [{ key: `u-${item.sender.id}`, label: item.sender.display_name }];
    }
    if (groupBy.value === 'recipient_user') {
      const out: { key: string; label: string }[] = [];
      for (const r of item.recipients) {
        if (r.kind === 'user') out.push({ key: `u-${r.id}`, label: r.label });
      }
      if (out.length === 0) {
        out.push({ key: 'no-user', label: t('share_list.group.no_user') });
      }
      return out;
    }
    if (groupBy.value === 'recipient_group' || groupBy.value === 'via_group') {
      const out: { key: string; label: string }[] = [];
      for (const r of item.recipients) {
        if (r.kind === 'group') out.push({ key: `g-${r.id}`, label: r.label });
      }
      if (out.length === 0) {
        out.push({ key: 'no-group', label: t('share_list.group.no_group') });
      }
      return out;
    }
    return [{ key: 'all', label: '' }];
  }

  const groupByOptions = computed<{ value: GroupBy; label: string }[]>(() => {
    if (box === 'outbox') {
      return [
        { value: 'none', label: t('share_list.group.none') },
        { value: 'recipient_user', label: t('share_list.group.recipient_user') },
        { value: 'recipient_group', label: t('share_list.group.recipient_group') },
      ];
    }
    return [
      { value: 'none', label: t('share_list.group.none') },
      { value: 'sender', label: t('share_list.group.sender') },
      { value: 'via_group', label: t('share_list.group.via_group') },
    ];
  });

  return {
    // state
    items,
    total,
    page,
    pageSize,
    loading,
    errorMsg,
    stateFilter,
    partyKind,
    partyUser,
    partyGroup,
    userQuery,
    userSuggestions,
    myGroups,
    subjectQuery,
    groupBy,
    sort,
    selectedIds,
    selectedCount,
    // computed
    groupedItems,
    groupByOptions,
    filtersActive,
    // methods
    pickUser,
    clearParty,
    clearAllFilters,
    pickGroup,
    load,
    isSelected,
    toggleSelected,
    clearSelection,
    setGroupSelection,
  };
}
