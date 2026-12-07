"""The rows of a list view, built once and refilled on every refresh.

Free of Tk, so the Linux leg can count what a refresh builds. The Inbox and
Outbox destroyed every row and built it again on each refresh and each switch
to their tab: seven CTk widgets a share, ~1,400 for a page of 200, all on the
Tk thread (audit 2026-12, C2-23).
"""

from __future__ import annotations

from typing import Any, Callable, Sequence


class RowPool:
    """``make(index)`` builds the row for grid row ``index``: an object with
    ``fill(entry)`` (show the entry, re-showing the row if it was hidden) and
    ``hide()``. ``show`` fills one row per entry, builds only the rows the pool
    still lacks, and hides the ones left over for a later, longer list."""

    def __init__(self, make: Callable[[int], Any]) -> None:
        self._make = make
        self._rows: list[Any] = []
        self._shown = 0

    def show(self, entries: Sequence[Any]) -> None:
        for index, entry in enumerate(entries):
            if index == len(self._rows):
                self._rows.append(self._make(index))
            self._rows[index].fill(entry)
        for row in self._rows[len(entries) : self._shown]:
            row.hide()
        self._shown = len(entries)
