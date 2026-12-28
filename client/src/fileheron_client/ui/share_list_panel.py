"""Inbox / Outbox table panel - v0.4.0 CustomTkinter port.

CTk doesn't have a real "table" widget. Each row is six labels + the
PillLabel state chip gridded into a ``CTkScrollableFrame``, built once
and refilled by every refresh (``row_pool.RowPool``).

The list endpoint already pages at 200 by default, so the row count
stays manageable even on busy instances.

v0.6.0: this panel now owns the drill-down into ``ShareDetailView``
instead of delegating up to ``MainWindow``. The list UI lives inside
``self._list_frame``; on row click we ``pack_forget`` that and
``pack`` a fresh ``ShareDetailView`` in its place. The view's
"← Back" button calls back into ``_drill_out`` which swaps the list
back in and refreshes."""

from __future__ import annotations

from typing import Callable, Optional

import customtkinter as ctk

from .. import api as api_pkg
from ..api import ApiClient
from ..i18n import t
from ..models import MeResponse, ShareListItem
from ._async import run_in_background
from .row_pool import RowPool
from .share_detail_view import ShareDetailView
from .share_format import STATE_FILTERS, has_more, list_cells, merge_page, party_options, share_state
from .widgets import PillLabel

# Column-header i18n keys + grid weights. Resolved at build time so
# they pick up the active locale; not re-resolved on locale switch.
_COL_KEYS = (
    "share_list.col_subject",
    "share_list.col_party",
    "share_list.col_files",
    "share_list.col_size",
    "share_list.col_created",
    "share_list.col_expires",
    "share_list.col_state",
)
_COL_WEIGHTS = (4, 3, 1, 1, 2, 2, 1)
# How many shares one request asks for; "Load more" asks for the next that many.
_PAGE_SIZE = 200


# v0.7.2: sort options match the SPA's GET /api/shares ?sort= values.
_SORT_OPTION_KEYS: list[tuple[str, str]] = [
    ("share_list.sort_created", "created_at"),
    ("share_list.sort_expires", "expires_at"),
    ("share_list.sort_subject", "subject"),
]


class ShareListPanel(ctk.CTkFrame):
    """Used twice - for the Inbox tab (box=inbox, shows sender) and
    the Outbox tab (box=outbox, shows recipients)."""

    def __init__(
        self,
        master,
        root: ctk.CTk,
        api: ApiClient,
        me: MeResponse,
        *,
        box: str,
        flash: Optional[Callable[[str], None]] = None,
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._app_root = root
        self._api = api
        self._me = me
        self._box = box
        self._flash = flash
        self._items: list[ShareListItem] = []
        self._detail_view: Optional[ShareDetailView] = None
        # Out-of-order guard: a tab switch fires refresh() while a slower
        # search or filter request is still in flight, and whichever answer
        # landed LAST used to win - so the table could show rows for a filter
        # that was no longer selected. Same `seq` idiom the web app uses.
        self._load_seq = 0
        self._build()
        # Initial load is kicked by main_window after deiconify so the
        # first paint happens after the window is visible.

    def _build(self) -> None:
        # All list-mode widgets live inside _list_frame so drill-in
        # can hide them with one pack_forget call.
        self._list_frame = ctk.CTkFrame(self, fg_color="transparent")
        self._list_frame.pack(fill="both", expand=True)

        # ---- Row 1: search + state filter + refresh
        row = ctk.CTkFrame(self._list_frame, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=(8, 4))

        self.search_var = ctk.StringVar()
        search = ctk.CTkEntry(
            row,
            textvariable=self.search_var,
            placeholder_text=t("share_list.search_placeholder"),
        )
        search.pack(side="left", fill="x", expand=True)
        search.bind("<Return>", lambda _e: self.refresh())

        # Cache resolved label→value maps for the two enum-style filters
        # so refresh() doesn't repeatedly walk the constant tuples.
        self._state_label_to_value = {t(k): v for (k, v) in STATE_FILTERS}
        self._sort_label_to_value = {t(k): v for (k, v) in _SORT_OPTION_KEYS}

        state_labels = list(self._state_label_to_value.keys())
        self.state_filter_var = ctk.StringVar(value=state_labels[0])
        state_menu = ctk.CTkOptionMenu(
            row,
            variable=self.state_filter_var,
            values=state_labels,
            command=lambda _v: self.refresh(),
            width=150,
        )
        state_menu.pack(side="left", padx=(8, 8))

        ctk.CTkButton(row, text=t("common.refresh"), command=self.refresh, width=90).pack(side="left")

        # ---- Row 2 (v0.7.2): sort + direction + party filter
        row2 = ctk.CTkFrame(self._list_frame, fg_color="transparent")
        row2.pack(fill="x", padx=8, pady=(0, 4))

        ctk.CTkLabel(row2, text=t("share_list.sort_label"), anchor="w").pack(side="left")
        sort_labels = list(self._sort_label_to_value.keys())
        self.sort_var = ctk.StringVar(value=sort_labels[0])
        sort_menu = ctk.CTkOptionMenu(
            row2,
            variable=self.sort_var,
            values=sort_labels,
            command=lambda _v: self.refresh(),
            width=120,
        )
        sort_menu.pack(side="left", padx=(6, 6))

        # Direction toggle: starts at desc (newest/farthest first - matches
        # the backend default + the old client behaviour).
        self._direction = "desc"
        self._direction_btn = ctk.CTkButton(
            row2,
            text=t("share_list.direction_desc"),
            command=self._toggle_direction,
            width=110,
        )
        self._direction_btn.pack(side="left", padx=(0, 12))

        # Party filter - distinct senders (inbox) or recipient users
        # (outbox) seen on the current page. Lightweight: no server
        # search, just the parties already present in _items. Refilled
        # by ``_rebuild_party_options`` after every successful refresh.
        self._any_party_label = t("share_list.party_any")
        party_label = t("share_list.party_inbox") if self._box == "inbox" else t("share_list.party_outbox")
        ctk.CTkLabel(row2, text=party_label, anchor="w").pack(side="left")
        self.party_var = ctk.StringVar(value=self._any_party_label)
        self._party_menu = ctk.CTkOptionMenu(
            row2,
            variable=self.party_var,
            values=[self._any_party_label],
            command=lambda _v: self.refresh(),
            width=180,
        )
        self._party_menu.pack(side="left", padx=(6, 0))
        # Map: party label → user_id (None for the "Anyone" sentinel), one
        # entry per PERSON (share_format.party_options). Refilled by
        # ``_rebuild_party_options`` on each refresh.
        self._party_id_by_label: dict[str, Optional[int]] = {self._any_party_label: None}

        # Header row (sticky above the scrollable content).
        header = ctk.CTkFrame(self._list_frame, fg_color=("gray80", "gray25"), corner_radius=4)
        header.pack(fill="x", padx=8, pady=(0, 2))
        col_labels = [t(k) for k in _COL_KEYS]
        # strict: the labels are derived from _COL_KEYS, so a mismatch with
        # _COL_WEIGHTS is a column added to one list and not the other.
        for col_idx, (col_name, weight) in enumerate(zip(col_labels, _COL_WEIGHTS, strict=True)):
            header.grid_columnconfigure(col_idx, weight=weight, uniform="cols")
            ctk.CTkLabel(
                header,
                text=col_name,
                anchor="w",
                font=ctk.CTkFont(weight="bold", size=11),
            ).grid(row=0, column=col_idx, sticky="ew", padx=6, pady=4)

        # Scrollable body - rows filled by _render.
        self._scroll = ctk.CTkScrollableFrame(self._list_frame, fg_color="transparent")
        self._scroll.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        for col_idx, weight in enumerate(_COL_WEIGHTS):
            self._scroll.grid_columnconfigure(col_idx, weight=weight, uniform="cols")
        self._row_pool = RowPool(lambda r: _ShareRow(self._scroll, r, self._drill_in))

        footer = ctk.CTkFrame(self._list_frame, fg_color="transparent")
        footer.pack(fill="x", padx=8, pady=(0, 8))
        self.status_var = ctk.StringVar(value="")
        ctk.CTkLabel(footer, textvariable=self.status_var, anchor="w").pack(side="left")
        # Shown only while the server has more than the list does: the list
        # stopped at its first 200 entries with no way to the older ones.
        self._more_btn = ctk.CTkButton(footer, text=t("share_list.load_more"), width=140, command=self._load_more)
        # The query the rows on screen answer, and how far into it they reach.
        self._query: Optional[dict] = None
        self._page = 1

    def _toggle_direction(self) -> None:
        self._direction = "asc" if self._direction == "desc" else "desc"
        self._direction_btn.configure(
            text=t("share_list.direction_asc") if self._direction == "asc" else t("share_list.direction_desc"),
        )
        self.refresh()

    def _rebuild_party_options(self) -> None:
        """v0.7.2: derive the Sender/Recipient OptionMenu values from
        the parties present in the current page of items. Cheap, no
        server search needed, and gives an immediate "filter to Alice"
        UX. Loss: parties not visible on the current page aren't
        selectable - acceptable given the 200-row page cap."""
        current = self._party_id_by_label.get(self.party_var.get())
        options = party_options(self._items, self._box)
        self._party_id_by_label = {self._any_party_label: None, **options}
        # Keep the selected PERSON selected (their label gains an email once a
        # namesake appears on the page); else back to Anyone.
        label = next((lbl for lbl, uid in options.items() if current is not None and uid == current), None)
        self.party_var.set(label or self._any_party_label)
        self._party_menu.configure(values=[self._any_party_label, *options])

    def refresh(self) -> None:
        state_value = self._state_label_to_value.get(
            self.state_filter_var.get(),
            "",
        )
        states = [state_value] if state_value else None
        sort_value = self._sort_label_to_value.get(
            self.sort_var.get(),
            "created_at",
        )
        party_id = self._party_id_by_label.get(self.party_var.get(), None)
        q = self.search_var.get().strip()
        # v0.7.2: split the same picker between the two backend params
        # depending on which box we're showing.
        sender_user_id: Optional[int] = party_id if self._box == "inbox" else None
        recipient_user_id: Optional[int] = party_id if self._box == "outbox" else None
        self._load(
            {
                "box": self._box,
                "q": q,
                "states": states,
                "sort": sort_value,
                "direction": self._direction,
                "sender_user_id": sender_user_id,
                "recipient_user_id": recipient_user_id,
            },
            page=1,
        )

    def _load_more(self) -> None:
        """The next page of the SAME query the rows on screen answer - not of
        whatever the filters read by now."""
        if self._query is not None:
            self._load(self._query, page=self._page + 1)

    def _load(self, query: dict, *, page: int) -> None:
        self.status_var.set(t("common.loading"))
        self._more_btn.configure(state="disabled")
        self._load_seq += 1
        mine = self._load_seq

        def _fetch():
            return api_pkg.list_shares(self._api, page=page, page_size=_PAGE_SIZE, **query)

        def _done(resp):
            if mine != self._load_seq:
                return  # superseded by a newer load
            self._items = merge_page(self._items, resp.items, page)
            self._query, self._page = query, page
            self.status_var.set(
                t("share_list.status_count", shown=len(self._items), total=resp.total),
            )
            self._more_btn.configure(state="normal")
            if has_more(len(self._items), resp.total, len(resp.items)):
                self._more_btn.pack(side="right")
            else:
                self._more_btn.pack_forget()
            self._rebuild_party_options()
            # v0.6.2: skip re-grid while drilled in. The list frame is
            # pack_forgot during drill-in, so a render() during that
            # time is just wasted CPU + GC churn (and a latent footgun
            # if a future refactor assumes _render only runs while the
            # list is visible). _drill_out fires its own refresh().
            if self._detail_view is None:
                self._render()

        def _failed(exc):
            if mine != self._load_seq:
                return
            self._more_btn.configure(state="normal")
            msg = exc.localized() if hasattr(exc, "localized") else str(exc)
            self.status_var.set(t("share_list.status_err", detail=msg))

        run_in_background(self._app_root, _fetch, on_done=_done, on_failed=_failed)

    def _render(self) -> None:
        self._row_pool.show([(item.id, list_cells(item, self._box), *share_state(item.state)) for item in self._items])

    # ---- drill-down navigation (v0.6.0) ---------------------------------

    def _drill_in(self, share_id: str) -> None:
        """Hide the list, pack a fresh ShareDetailView in its place."""
        if self._detail_view is not None:
            # Already viewing something - replace with the new share.
            self._detail_view.destroy()
            self._detail_view = None
        else:
            self._list_frame.pack_forget()
        self._detail_view = ShareDetailView(
            self,
            self._app_root,
            self._api,
            share_id,
            self._me,
            on_back=self._drill_out,
            on_mutated=self.refresh,
            flash=self._flash,
        )
        self._detail_view.pack(fill="both", expand=True)

    def _drill_out(self) -> None:
        """Destroy the detail view, restore the list, refresh."""
        if self._detail_view is not None:
            self._detail_view.destroy()
            self._detail_view = None
        self._list_frame.pack(fill="both", expand=True)
        self.refresh()


class _ShareRow:
    """One Inbox/Outbox row - six text cells and the state pill - built once
    and refilled by every later refresh (`RowPool`). A click opens the share
    the row shows NOW, so the handlers are bound once."""

    def __init__(self, scroll: ctk.CTkScrollableFrame, r: int, open_share: Callable[[str], None]) -> None:
        self.share_id = ""
        self._hidden = False
        self._tone: Optional[str] = None

        def open_handler(_e) -> None:
            open_share(self.share_id)

        cells = [
            ctk.CTkLabel(scroll, text="", anchor="w", justify="left", wraplength=0, cursor="hand2")
            for _ in range(len(_COL_KEYS) - 1)
        ]
        self._pill = PillLabel(scroll, cursor="hand2")
        self._widgets = [*cells, self._pill]
        self._texts: list[Optional[str]] = [None] * len(self._widgets)
        # grid_forget, not grid_remove, to hide: CTk re-runs a widget's last
        # grid() call on a DPI change, which would bring a removed row back.
        self._grid = [{"row": r, "column": c, "sticky": "ew", "padx": 6, "pady": 2} for c in range(len(cells))]
        self._grid.append({"row": r, "column": len(cells), "sticky": "w", "padx": 6, "pady": 2})
        for widget, opts in zip(self._widgets, self._grid, strict=True):
            widget.grid(**opts)
            widget.bind("<Button-1>", open_handler)
            widget.bind("<Double-Button-1>", open_handler)

    def fill(self, entry: tuple) -> None:
        self.share_id, cells, pill_text, tone = entry
        for i, text in enumerate((*cells, pill_text)):
            if text != self._texts[i]:
                self._widgets[i].configure(text=text)
                self._texts[i] = text
        if tone != self._tone:
            self._pill.setState(tone)
            self._tone = tone
        if self._hidden:
            for widget, opts in zip(self._widgets, self._grid, strict=True):
                widget.grid(**opts)
            self._hidden = False

    def hide(self) -> None:
        for widget in self._widgets:
            widget.grid_forget()
        self._hidden = True
