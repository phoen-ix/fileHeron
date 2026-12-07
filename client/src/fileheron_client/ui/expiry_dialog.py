"""Edit-expiry modal - date picker + Never checkbox. v0.4.0 CTk port.

The caller invokes ``show_modal()`` which blocks and returns:

- ``("set", datetime)`` - user picked a future datetime
- ``("clear", None)`` - user checked the Never box
- ``None`` - dialog was cancelled (no-op)

Pre-fills the picker from ``current`` if non-None; otherwise defaults
to ``now + 7 days`` (matches the SPA's ExpiryPicker default) and ticks
the Never box (most expiry edits are either "shorten" or "remove
entirely")."""

from __future__ import annotations

from datetime import datetime
from typing import Optional, Tuple

import customtkinter as ctk

from ..formatters import display_timezone, expiry_from_fields, expiry_prefill, timezone_label
from ..i18n import t
from .date_entry import DateEntry
from .widgets import modal_dialog, ok_cancel_row


class ExpiryDialog:
    def __init__(self, parent, current: Optional[datetime] = None) -> None:
        self._win, outer = modal_dialog(parent, t("expiry_dialog.title"), 460, 300)

        default = expiry_prefill(current)
        self._result: Optional[Tuple[str, Optional[datetime]]] = None

        ctk.CTkLabel(
            outer,
            text=t("expiry_dialog.intro") + "  " + t("common.timezone_note", tz=timezone_label()),
            anchor="w",
        ).pack(fill="x", pady=(0, 12))

        # DateEntry is date-only; pair with HH/MM CTk entries
        # to recover the datetime granularity Qt's QDateTimeEdit gave us
        # in one widget.
        date_row = ctk.CTkFrame(outer, fg_color="transparent")
        date_row.pack(fill="x", pady=(0, 8))

        ctk.CTkLabel(date_row, text=t("expiry_dialog.date_label"), width=60, anchor="w").pack(side="left")
        # mindate=today disables past days in the picker grid.
        self._date = DateEntry(
            date_row,
            year=default.year,
            month=default.month,
            day=default.day,
            mindate=(datetime.now(tz=display_timezone()) if display_timezone() else datetime.now()).date(),
        )
        self._date.pack(side="left", padx=(0, 8))

        ctk.CTkLabel(date_row, text=t("expiry_dialog.time_label"), width=40, anchor="w").pack(side="left", padx=(8, 0))
        self._hour_var = ctk.StringVar(value=f"{default.hour:02d}")
        self._hour_entry = ctk.CTkEntry(date_row, textvariable=self._hour_var, width=50)
        self._hour_entry.pack(side="left")
        ctk.CTkLabel(date_row, text=":").pack(side="left", padx=4)
        self._minute_var = ctk.StringVar(value=f"{default.minute:02d}")
        self._minute_entry = ctk.CTkEntry(date_row, textvariable=self._minute_var, width=50)
        self._minute_entry.pack(side="left")

        self._never_var = ctk.BooleanVar(value=(current is None))
        ctk.CTkCheckBox(
            outer,
            text=t("expiry_dialog.never_label"),
            variable=self._never_var,
            command=self._on_never_toggled,
        ).pack(anchor="w", pady=(8, 4))

        ctk.CTkLabel(
            outer,
            text=t("expiry_dialog.never_help"),
            wraplength=420,
            justify="left",
            text_color="gray",
        ).pack(fill="x", pady=(0, 12))

        ok_cancel_row(self._win, outer, self._on_ok)

        # Apply initial enabled/disabled state.
        self._on_never_toggled()

    def _on_never_toggled(self) -> None:
        state = "disabled" if self._never_var.get() else "normal"
        # The clock fields too, as on the new-share form: an editable time
        # beside a greyed date read as if the time still counted.
        # (DateEntry.configure forwards state to its entry + button.)
        for w in (self._date, self._hour_entry, self._minute_entry):
            try:
                w.configure(state=state)
            except Exception:
                pass

    def _on_ok(self) -> None:
        if self._never_var.get():
            self._result = ("clear", None)
            self._win.destroy()
            return
        try:
            hh = int(self._hour_var.get())
            mm = int(self._minute_var.get())
            if not (0 <= hh < 24) or not (0 <= mm < 60):
                raise ValueError
        except ValueError:
            # Cheap inline validation - clear the result and bail.
            from ._messagebox import warn

            warn(
                self._win,
                t("expiry_dialog.err_invalid_time_title"),
                t("expiry_dialog.err_invalid_time_body"),
            )
            return
        # The date field is free text: a typed 13.12.2026 raised out of this
        # handler, and OK (and Enter) silently did nothing.
        try:
            d = self._date.get_date()
        except ValueError:
            from ._messagebox import warn

            warn(
                self._win,
                t("expiry_dialog.err_invalid_date_title"),
                t("expiry_dialog.err_invalid_date_body"),
            )
            return
        # Interpreted in the SAME zone it is rendered in. Building a naive
        # local datetime meant a laptop in another timezone than the instance
        # sent an instant six hours from the one the operator typed, and the
        # recipient's browser then showed that other instant (audit #2).
        zone = display_timezone()
        chosen = expiry_from_fields(d, hh, mm)
        now = datetime.now(tz=zone) if zone else datetime.now()
        if chosen <= now:
            from ._messagebox import warn

            warn(
                self._win,
                t("expiry_dialog.err_past_title"),
                t("expiry_dialog.err_past_body"),
            )
            return
        self._result = ("set", chosen)
        self._win.destroy()

    def show_modal(self) -> Optional[Tuple[str, Optional[datetime]]]:
        self._win.after_idle(lambda: (self._win.grab_set(), self._win.focus_force()))
        self._win.wait_window()
        return self._result
