"""Add files to an existing active share (v0.10.0).

A NON-blocking ``CTkToplevel`` (deliberately NOT a ``wait_window`` modal like
``ExpiryDialog``): the uploads run in background threads and marshal their
progress to the Tk main loop, so a blocking modal would freeze them. Mirrors
``UploadProgressView``'s per-file row + ``start_upload`` orchestration, adds a
file picker + a "notify recipients" checkbox, and on completion calls
``register_files_added`` (best-effort) so the share's recipients are re-notified
when asked. Owner + active is enforced server-side by the upload endpoints.

A failed file keeps the dialog open with its reason on the row, its remove
button back and Upload retrying the files that have not gone through. It used
to close with "Added 2 file(s)" in green after one of three had failed, the
reason discarded. The files that did go through are registered once, when the
dialog closes, so a retry does not notify the recipients twice.
"""

from __future__ import annotations

import threading
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from .. import api as api_pkg
from ..api import ApiClient
from ..i18n import t
from ._async import run_in_background
from .app import center_window
from .upload_worker import start_upload
from .widgets import alive, human_size

_DONE_FG = ("#166534", "#bbf7d0")
_FAILED_FG = ("#991b1b", "#fecaca")


class AddFilesDialog:
    def __init__(
        self,
        root: ctk.CTk,
        api: ApiClient,
        share_id: str,
        subject: str,
        notify_default: bool,
        *,
        on_added: Callable[[], None],
        flash: Optional[Callable[[str], None]] = None,
        owner=None,
    ) -> None:
        # Keep the root on _app_root - never assign self._root (it shadows
        # tkinter.Misc and breaks event dispatch on widget subclasses; harmless
        # here but we keep the convention).
        self._app_root = root
        self._api = api
        self._share_id = share_id
        self._on_added = on_added
        self._flash = flash
        # path_str -> {"path": Path, "size": int, "row", "bar", "status",
        #   "remove", "reason" (label, once failed), "state" ("pending" |
        #   "uploading" | "done" | "failed" | "cancelled"), "cancel" (Event)}
        self._rows: dict[str, dict] = {}
        # Every file that went through, across Upload rounds.
        self._file_ids: list[str] = []
        self._completed = 0
        self._failed = 0
        self._cancelled = 0
        self._total = 0
        self._uploading = False
        self._finishing = False

        self._win = ctk.CTkToplevel(root)
        self._win.title(t("add_files.title"))
        center_window(self._win, 560, 470)
        self._win.transient(root)

        outer = ctk.CTkFrame(self._win, fg_color="transparent")
        outer.pack(fill="both", expand=True, padx=18, pady=18)

        ctk.CTkLabel(
            outer,
            text=t("add_files.intro", subject=subject or t("share_list.no_subject")),
            anchor="w",
            wraplength=500,
            justify="left",
        ).pack(fill="x", pady=(0, 10))

        top_row = ctk.CTkFrame(outer, fg_color="transparent")
        top_row.pack(fill="x")
        self._add_btn = ctk.CTkButton(
            top_row,
            text=t("add_files.add_btn"),
            command=self._pick_files,
            width=140,
        )
        self._add_btn.pack(side="left")
        self._empty_var = ctk.StringVar(value=t("add_files.no_files"))
        ctk.CTkLabel(
            top_row,
            textvariable=self._empty_var,
            anchor="w",
            text_color="gray",
        ).pack(side="left", padx=(10, 0))

        self._scroll = ctk.CTkScrollableFrame(
            outer,
            fg_color=("gray90", "gray20"),
            height=200,
        )
        self._scroll.pack(fill="both", expand=True, pady=(8, 8))
        self._scroll.grid_columnconfigure(0, weight=1)

        self._notify_var = ctk.BooleanVar(value=notify_default)
        self._notify_cb = ctk.CTkCheckBox(
            outer,
            text=t("add_files.notify_label"),
            variable=self._notify_var,
        )
        self._notify_cb.pack(anchor="w", pady=(0, 8))

        self._status_var = ctk.StringVar(value="")
        ctk.CTkLabel(outer, textvariable=self._status_var, anchor="w").pack(
            fill="x",
            pady=(0, 8),
        )

        btn_row = ctk.CTkFrame(outer, fg_color="transparent")
        btn_row.pack(fill="x")
        self._upload_btn = ctk.CTkButton(
            btn_row,
            text=t("add_files.upload_btn"),
            command=self._start,
            width=140,
        )
        self._upload_btn.pack(side="right")
        # Close, or - while uploads run - Cancel them (_on_close_btn).
        self._close_btn = ctk.CTkButton(
            btn_row,
            text=t("add_files.close_btn"),
            command=self._on_close_btn,
            width=110,
            fg_color="gray",
        )
        self._close_btn.pack(side="right", padx=(0, 8))

        self._refresh_upload_enabled()
        self._win.bind(
            "<Escape>",
            lambda _e: None if self._uploading else self._close(),
        )
        # The window's X: closed mid-upload it used to vanish while the uploads
        # ran on unseen; it cancels them now, like the Cancel button.
        self._win.protocol("WM_DELETE_WINDOW", self._on_close_btn)
        if owner is not None:
            # The share page ends with the session (sign-out, expiry), and so
            # does this dialog: on the app root it outlived both, its uploads
            # and their registration running on with the ended session.
            owner.bind("<Destroy>", self._on_owner_gone, add="+")

        # Modal focus WITHOUT wait_window - the uploads are async.
        self._win.after_idle(lambda: (self._win.grab_set(), self._win.focus_force()))

    # ---- file list -------------------------------------------------------

    def _pick_files(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self._win,
            title=t("add_files.pick_title"),
        )
        for p in paths:
            if str(p) not in self._rows:
                self._add_row(Path(p))
        self._empty_var.set("" if self._rows else t("add_files.no_files"))
        self._refresh_upload_enabled()

    def _add_row(self, path: Path) -> None:
        ps = str(path)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        row = ctk.CTkFrame(self._scroll, fg_color="transparent")
        row.grid(row=len(self._rows), column=0, sticky="ew", padx=4, pady=2)
        row.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(row, text=path.name, anchor="w").grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(
            row,
            text=human_size(size),
            anchor="e",
            text_color="gray",
            width=80,
        ).grid(row=0, column=1, padx=8)
        bar = ctk.CTkProgressBar(row, width=140)
        bar.set(0)
        status = ctk.CTkLabel(row, text=t("add_files.state_pending"), width=90, anchor="w")
        text_color = status.cget("text_color")
        remove = ctk.CTkButton(
            row,
            text="✕",
            width=28,
            fg_color="transparent",
            border_width=1,
            hover_color=("gray85", "gray25"),
            text_color=("gray10", "gray90"),
            command=lambda key=ps: self._remove_row(key),
        )
        remove.grid(row=0, column=2, padx=(8, 0))  # bar/status appear on upload
        self._rows[ps] = {
            "path": path,
            "size": size,
            "row": row,
            "bar": bar,
            "status": status,
            "remove": remove,
            "reason": None,
            "state": "pending",
            "cancel": None,
            "text_color": text_color,
        }

    def _remove_row(self, key: str) -> None:
        if self._rows.get(key, {}).get("state") == "done":
            return  # it is in the share
        row = self._rows.pop(key, None)
        if row is not None and alive(row["row"]):
            row["row"].destroy()
        self._empty_var.set("" if self._rows else t("add_files.no_files"))
        self._refresh_upload_enabled()

    def _to_upload(self) -> list[dict]:
        """The rows Upload sends: never one that has gone through."""
        return [row for row in self._rows.values() if row["state"] != "done"]

    def _refresh_upload_enabled(self) -> None:
        if alive(self._upload_btn):
            self._upload_btn.configure(
                state="normal" if (self._to_upload() and not self._uploading) else "disabled",
            )

    # ---- upload ----------------------------------------------------------

    def _start(self) -> None:
        rows = self._to_upload()
        if self._uploading or not rows:
            return
        self._uploading = True
        self._completed = 0
        self._failed = 0
        self._cancelled = 0
        self._total = len(rows)
        self._add_btn.configure(state="disabled")
        self._notify_cb.configure(state="disabled")
        self._close_btn.configure(text=t("add_files.cancel_btn"))
        self._upload_btn.configure(state="disabled")
        self._status_var.set(t("add_files.status_uploading", n=self._total))
        for row in rows:
            row["state"] = "uploading"
            row["cancel"] = threading.Event()
            row["remove"].grid_remove()
            if row["reason"] is not None:
                row["reason"].destroy()
                row["reason"] = None
            row["bar"].set(0)
            row["bar"].grid(row=0, column=2, padx=(0, 8))
            row["status"].configure(text=t("add_files.state_pending"), text_color=row["text_color"])
            row["status"].grid(row=0, column=3, sticky="w")
            start_upload(
                self._app_root,
                self._api,
                share_id=self._share_id,
                file_path=row["path"],
                on_progress=self._on_progress,
                on_done=self._on_one_done,
                on_failed=self._on_one_failed,
                cancel=row["cancel"],
                on_cancelled=self._on_one_cancelled,
            )

    def _on_close_btn(self) -> None:
        if not self._uploading:
            self._close()
            return
        for row in self._rows.values():
            if row["state"] == "uploading" and row["cancel"] is not None:
                row["cancel"].set()
        self._close_btn.configure(state="disabled")
        self._status_var.set(t("add_files.status_cancelling"))

    def _on_progress(self, path: str, done: int, total: int) -> None:
        if not alive(self._win):
            return
        row = self._rows.get(path)
        if row is None:
            return
        denom = total if total > 0 else max(1, row["size"])
        try:
            row["bar"].set(max(0.0, min(1.0, done / denom)))
            row["status"].configure(text=t("add_files.state_uploading"))
        except Exception:
            pass

    def _on_one_done(self, path: str, file_id: str) -> None:
        if file_id:
            self._file_ids.append(file_id)
        row = self._rows.get(path)
        if row is not None:
            row["state"] = "done"
            if alive(row["bar"]):
                try:
                    row["bar"].set(1.0)
                    row["status"].configure(text=t("add_files.state_done"), text_color=_DONE_FG)
                except Exception:
                    pass
        self._completed += 1
        self._maybe_finish()

    def _on_one_failed(self, path: str, message: str) -> None:
        row = self._rows.get(path)
        if row is not None:
            row["state"] = "failed"
            if alive(row["row"]):
                try:
                    row["status"].configure(text=t("add_files.state_failed"), text_color=_FAILED_FG)
                    # The reason on the row, and the remove button back.
                    row["reason"] = ctk.CTkLabel(
                        row["row"],
                        text=message,
                        text_color=_FAILED_FG,
                        anchor="w",
                        justify="left",
                        wraplength=480,
                    )
                    row["reason"].grid(row=1, column=0, columnspan=5, sticky="ew")
                    row["remove"].grid(row=0, column=4, padx=(8, 0))
                except Exception:
                    pass
        self._completed += 1
        self._failed += 1
        self._maybe_finish()

    def _on_one_cancelled(self, path: str) -> None:
        row = self._rows.get(path)
        if row is not None:
            row["state"] = "cancelled"
            if alive(row["status"]):
                try:
                    row["status"].configure(text=t("add_files.state_cancelled"), text_color=row["text_color"])
                except Exception:
                    pass
        self._completed += 1
        self._cancelled += 1
        self._maybe_finish()

    def _maybe_finish(self) -> None:
        if self._completed < self._total:
            return
        self._uploading = False
        if self._failed and not self._cancelled:
            # Stay open: the reasons are on the rows, and Upload retries the
            # files that have not gone through.
            for w in (self._add_btn, self._notify_cb, self._close_btn):
                if alive(w):
                    w.configure(state="normal")
            if alive(self._close_btn):
                self._close_btn.configure(text=t("add_files.close_btn"))
            self._refresh_upload_enabled()
            if alive(self._win):
                key = "add_files.status_all_failed" if not self._file_ids else "add_files.status_some_failed"
                self._status_var.set(t(key, failed=self._failed, total=self._total))
            return
        # Everything went through, or the user cancelled: done here.
        self._close()

    def _on_owner_gone(self, _event=None) -> None:
        if self._finishing:
            return
        self._finishing = True
        for row in self._rows.values():
            if row["cancel"] is not None:
                row["cancel"].set()
        if alive(self._win):
            self._win.destroy()

    def _close(self) -> None:
        """Close the dialog, registering what went through (once)."""
        if self._finishing:
            return
        self._finishing = True
        if not self._file_ids:
            if alive(self._win):
                self._win.destroy()
            return
        notify = bool(self._notify_var.get())
        file_ids = list(self._file_ids)
        left = sum(1 for row in self._rows.values() if row["state"] != "done")

        def _do():
            return api_pkg.register_files_added(
                self._api,
                self._share_id,
                notify=notify,
                file_ids=file_ids,
            )

        def _finish(registered_ok: bool):
            # Files are uploaded + attached regardless; reload the detail view.
            self._on_added()
            if self._flash is not None:
                # "Recipients could not be notified" only when they were meant
                # to be: with Notify unticked a failed registration notified
                # nobody by design, and the files are in the share either way
                # (audit 2026-11-08).
                if registered_ok or not notify:
                    if left:
                        self._flash(
                            t("add_files.toast_added_some", n=len(file_ids), total=len(file_ids) + left),
                            kind="error",
                        )
                    else:
                        self._flash(t("add_files.toast_added", n=len(file_ids)), kind="success")
                else:
                    self._flash(t("add_files.notify_failed"), kind="error")

        if alive(self._win):
            self._win.destroy()
        # register_files_added failing (e.g. server < v1.12.0) must NOT lose the
        # upload - the files are already in the share. Degrade gracefully.
        run_in_background(
            self._app_root,
            _do,
            on_done=lambda _resp: _finish(True),
            on_failed=lambda _exc: _finish(False),
        )
