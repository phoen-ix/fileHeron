"""New-share form (v0.4.0 CTk port): subject + message + recipient
picker + expiry + optional public link + drag-drop file list +
byte-driven aggregate progress."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk
from tkinterdnd2 import DND_FILES

from .. import api as api_pkg
from ..api import ApiClient
from ..formatters import display_timezone, timezone_label
from ..i18n import t
from ..models import MeResponse, ShareResponse
from .date_entry import DateEntry
from .recipient_picker import RecipientPickerWidget
from .share_format import client_kept_text
from .upload_progress_view import UploadProgressView
from .widgets import alive, human_size

logger = logging.getLogger("fileheron_client.ui.upload")


class UploadPanel(ctk.CTkFrame):
    def __init__(
        self,
        master,
        root: ctk.CTk,
        api: ApiClient,
        me: MeResponse,
        *,
        flash: Optional[Callable[[str], None]] = None,
        on_view_outbox: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(master)
        self._app_root = root
        self._api = api
        # Clients submit to the whole company - no recipient picker, kind=inbound.
        # Staff pick recipients and send outbound. Mirrors the web SPA.
        self._is_client = me.role == "client"
        # A client is not asked how long the upload is kept: the company sets
        # that once (server v2.41.0), and the form's fields changed nothing.
        self._client_kept_days = me.client_upload_retention_days if self._is_client else None
        # Policy from /me, like the web app's ShareCreate: an account the
        # public-link policy excludes used to be offered the checkbox anyway
        # and learn of the refusal as 403 PUBLIC_LINK_NOT_ALLOWED after
        # filling in the whole form.
        self._public_link_allowed = getattr(me, "can_create_public_link", True) is not False
        # The create request sends no notify flag, so the server applies this
        # same default; the batch-complete signal repeats it.
        self._notify_default = getattr(me, "share_notify_recipients_default", True)
        self._flash = flash
        self._on_view_outbox = on_view_outbox
        self._files: list[Path] = []
        # Set while drilled into the upload-progress view (see _on_created).
        self._progress_view: Optional[UploadProgressView] = None
        # None when the policy hides the section (see _build_public_link_section).
        self._pl_enabled: Optional[ctk.BooleanVar] = None
        self._build()

    def _toast(self, text: str, kind: str = "info") -> None:
        """Non-modal notice (replaces interrupting mb.warn/info popups). Falls
        back to the panel's status line if no toast callback was wired."""
        if self._flash is not None:
            self._flash(text, kind=kind)
        else:
            self.status_var.set(text)

    def _build(self) -> None:
        # v0.4.25 layout - designed to fit in 1000x640 without clipping:
        #   row 0: Subject (full width)
        #   row 1: Message textbox (full width, 50px tall)
        #   row 2: 2-col grid - Recipients (left) | Expires (right)
        #   row 3: Public link as ONE compact inline row
        #   row 4: Files header + scrollable list (fills slack)
        #   row 5 (PINNED BOTTOM): Add files / Clear list /
        #          status text / Create share + upload + progress bar
        self._form_outer = ctk.CTkFrame(self, fg_color="transparent")
        self._form_outer.pack(fill="both", expand=True, padx=8, pady=8)

        # ---- Bottom-pinned action area (packed FIRST so side=bottom
        # claims its space; later top-packed widgets fill above it).
        # Per-file progress + the public-link result now live on the
        # dedicated UploadProgressView (drilled into on send).

        action_row = ctk.CTkFrame(self._form_outer, fg_color="transparent")
        action_row.pack(side="bottom", fill="x", pady=(6, 0))
        ctk.CTkButton(action_row, text=t("upload.add_files_btn"), command=self._on_add).pack(side="left")
        ctk.CTkButton(
            action_row,
            text=t("upload.clear_list_btn"),
            command=self._on_clear_files,
            fg_color="gray",
        ).pack(side="left", padx=(8, 0))
        self.send_btn = ctk.CTkButton(
            action_row,
            text=t("upload.send_btn"),
            command=self._on_send,
            width=220,
        )
        self.send_btn.pack(side="right")
        self.status_var = ctk.StringVar(value="")
        ctk.CTkLabel(
            action_row,
            textvariable=self.status_var,
            anchor="w",
        ).pack(side="left", fill="x", expand=True, padx=(16, 16))

        # ---- Top form ----

        # Subject + Message (full width)
        self._subject_label = ctk.CTkLabel(self._form_outer, text=t("upload.subject_label"), anchor="w")
        self._subject_label.pack(fill="x")
        self.subject_var = ctk.StringVar()
        ctk.CTkEntry(
            self._form_outer,
            textvariable=self.subject_var,
            placeholder_text=t("upload.subject_placeholder"),
        ).pack(fill="x", pady=(0, 6))

        ctk.CTkLabel(self._form_outer, text=t("upload.message_label"), anchor="w").pack(fill="x")
        self.message_text = ctk.CTkTextbox(self._form_outer, height=50)
        self.message_text.pack(fill="x", pady=(0, 8))

        # Two-column row: Recipients (left) | Expires (right)
        two_col = ctk.CTkFrame(self._form_outer, fg_color="transparent")
        two_col.pack(fill="x", pady=(0, 8))
        two_col.grid_columnconfigure(0, weight=1, uniform="cols")
        two_col.grid_columnconfigure(1, weight=1, uniform="cols")

        left_col = ctk.CTkFrame(two_col, fg_color="transparent")
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        ctk.CTkLabel(left_col, text=t("upload.recipients_label"), anchor="w").pack(fill="x")
        self.recipients: Optional[RecipientPickerWidget] = None
        if self._is_client:
            # Client → the company: no recipient selection.
            box = ctk.CTkFrame(left_col, border_width=1, fg_color="transparent")
            box.pack(fill="x")
            ctk.CTkLabel(
                box,
                text=t("upload.to_company"),
                anchor="w",
                text_color="gray",
                wraplength=320,
                justify="left",
            ).pack(fill="x", padx=6, pady=6)
        else:
            # v0.5.1: bordered group around the recipients widget so the
            # section reads as one block (matches Expires + Public link).
            rec_box = ctk.CTkFrame(left_col, border_width=1, fg_color="transparent")
            rec_box.pack(fill="x")
            self.recipients = RecipientPickerWidget(rec_box, self._app_root, self._api)
            self.recipients.pack(fill="x", padx=6, pady=6)

        right_col = ctk.CTkFrame(two_col, fg_color="transparent")
        right_col.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        if self._client_kept_days is not None:
            self._build_client_kept_note(right_col)
            # The fields still exist, unshown, so everything that reads them
            # keeps working; the server takes the company's period regardless.
            self._build_expiry_section(ctk.CTkFrame(right_col))
        else:
            self._build_expiry_section(right_col)

        # Public link - one compact inline row instead of a boxed
        # 4-row sub-form. Saves ~110 px of vertical space.
        if self._public_link_allowed:
            self._build_public_link_section(self._form_outer)

        # Files: label + scrollable list. Expands to fill leftover
        # space between the form above and the pinned action row.
        ctk.CTkLabel(self._form_outer, text=t("upload.files_label"), anchor="w").pack(fill="x")
        self._file_list_frame = ctk.CTkScrollableFrame(
            self._form_outer,
            fg_color=("gray90", "gray20"),
            height=80,
        )
        self._file_list_frame.pack(fill="both", expand=True, pady=(2, 0))

        # v0.5.0: drag-drop target + click-to-browse on the file area.
        # The try/except keeps the button-only flow working if
        # tkinterdnd2's Tcl extension fails to load for any reason.
        try:
            self._file_list_frame.drop_target_register(DND_FILES)
            self._file_list_frame.dnd_bind("<<Drop>>", self._on_drop)
        except Exception:
            logger.warning("tkinterdnd2 drop registration failed; click-only mode")
        self._file_list_frame.bind("<Button-1>", lambda _e: self._on_add())
        self._file_list_frame.configure(cursor="hand2")

        self._empty_var = ctk.StringVar(value=t("upload.files_empty"))
        self._empty_label = ctk.CTkLabel(
            self._file_list_frame,
            textvariable=self._empty_var,
            text_color="gray",
            cursor="hand2",
        )
        self._empty_label.bind("<Button-1>", lambda _e: self._on_add())
        self._empty_label.pack(pady=12)

    def _build_client_kept_note(self, parent) -> None:
        text = client_kept_text(self._client_kept_days or 0)
        ctk.CTkLabel(parent, text=t("upload.kept_label"), anchor="w").pack(fill="x")
        box = ctk.CTkFrame(parent, border_width=1, fg_color="transparent")
        box.pack(fill="x")
        ctk.CTkLabel(box, text=text, anchor="w", text_color="gray", wraplength=320, justify="left").pack(
            fill="x", padx=6, pady=6
        )

    def _build_expiry_section(self, parent) -> None:
        ctk.CTkLabel(parent, text=t("upload.expires_label"), anchor="w").pack(fill="x")
        # v0.5.1: bordered group around the expiry controls (date,
        # Never checkbox, per-share download limit).
        box = ctk.CTkFrame(parent, border_width=1, fg_color="transparent")
        box.pack(fill="x")
        inner = ctk.CTkFrame(box, fg_color="transparent")
        inner.pack(fill="x", padx=6, pady=6)

        row = ctk.CTkFrame(inner, fg_color="transparent")
        row.pack(fill="x", pady=(0, 4))

        self._expiry_date = DateEntry(row)
        self._expiry_date.pack(side="left")
        ctk.CTkLabel(row, text="@", width=20).pack(side="left", padx=4)
        self._expiry_hour = ctk.StringVar()
        self._expiry_hour_entry = ctk.CTkEntry(row, textvariable=self._expiry_hour, width=50)
        self._expiry_hour_entry.pack(side="left")
        ctk.CTkLabel(row, text=":", width=10).pack(side="left")
        self._expiry_min = ctk.StringVar()
        self._expiry_min_entry = ctk.CTkEntry(row, textvariable=self._expiry_min, width=50)
        self._expiry_min_entry.pack(side="left")
        self._apply_expiry_default()
        ctk.CTkLabel(
            row,
            text=t("common.timezone_note", tz=timezone_label()),
            anchor="w",
            text_color="gray",
        ).pack(side="left", padx=(8, 0))

        self._never_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            inner,
            text=t("upload.never_label"),
            variable=self._never_var,
            command=self._on_never_toggled,
        ).pack(anchor="w", pady=(4, 4))

        # v0.4.26: per-share download limit for AUTHENTICATED
        # recipients (backend feature shipped in v1.1.0). Separate
        # from the public-link limit further down. Blank = unlimited.
        limit_row = ctk.CTkFrame(inner, fg_color="transparent")
        limit_row.pack(fill="x", anchor="w")
        ctk.CTkLabel(limit_row, text=t("upload.download_limit_label"), anchor="w").pack(side="left")
        self._share_limit = ctk.StringVar(value="")
        ctk.CTkEntry(
            limit_row,
            textvariable=self._share_limit,
            placeholder_text=t("upload.download_limit_placeholder"),
            width=80,
        ).pack(side="left", padx=(8, 0))

    def _apply_expiry_default(self) -> None:
        """A week from now, and no earlier day offered - computed when the form
        is built AND when it is reset for the next share: computed once at
        sign-in, the default of a client left running for days was already in
        the past. Default, minimum and the value the user types are all the
        INSTANCE's wall clock, matching ExpiryDialog and the web interface -
        see _collect_expiry."""
        zone = display_timezone()
        now = datetime.now(tz=zone) if zone else datetime.now()
        default = now + timedelta(days=7)
        self._expiry_date.set_mindate(now.date())
        self._expiry_date.set_date(default.date())
        self._expiry_hour.set(f"{default.hour:02d}")
        self._expiry_min.set(f"{default.minute:02d}")

    def _on_never_toggled(self) -> None:
        state = "disabled" if self._never_var.get() else "normal"
        # The clock fields too - "Never" greyed the date and left an editable
        # time beside it, which read as if the time still counted.
        for w in (self._expiry_date, self._expiry_hour_entry, self._expiry_min_entry):
            try:
                w.configure(state=state)
            except Exception:
                pass

    def _build_public_link_section(self, parent) -> None:
        # v0.5.1: bordered group with a collapsible fields-row.
        # Initially only the [✓] Public link checkbox shows inside
        # the box. Ticking the checkbox packs the Password / Limit /
        # Notify row; unticking it hides them again (no more
        # always-greyed-out controls - pack/forget instead of
        # disable/enable). _collect_public_link() returns None when
        # the checkbox is off, so the submit path is unchanged.
        ctk.CTkLabel(parent, text=t("upload.public_link_label"), anchor="w").pack(fill="x")
        box = ctk.CTkFrame(parent, border_width=1, fg_color="transparent")
        box.pack(fill="x", pady=(0, 4))
        inner = ctk.CTkFrame(box, fg_color="transparent")
        inner.pack(fill="x", padx=6, pady=6)

        self._pl_enabled = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            inner,
            text=t("upload.include_public_link"),
            variable=self._pl_enabled,
            command=self._on_public_link_toggled,
        ).pack(anchor="w")

        # Fields row - packed only when _pl_enabled is on.
        self._pl_fields_row = ctk.CTkFrame(inner, fg_color="transparent")
        # NOT packed here - _on_public_link_toggled controls visibility.

        ctk.CTkLabel(self._pl_fields_row, text=t("upload.pl_password"), anchor="w").pack(side="left", padx=(0, 4))
        self._pl_password = ctk.StringVar()
        self._pl_password_entry = ctk.CTkEntry(
            self._pl_fields_row,
            textvariable=self._pl_password,
            show="*",
            placeholder_text=t("upload.pl_password_placeholder"),
            width=140,
        )
        self._pl_password_entry.pack(side="left")

        ctk.CTkLabel(self._pl_fields_row, text=t("upload.pl_limit"), anchor="w").pack(side="left", padx=(12, 4))
        self._pl_limit = ctk.StringVar(value="")
        self._pl_limit_entry = ctk.CTkEntry(
            self._pl_fields_row,
            textvariable=self._pl_limit,
            placeholder_text=t("upload.pl_limit_placeholder"),
            width=80,
        )
        self._pl_limit_entry.pack(side="left")

        self._pl_notify = ctk.BooleanVar(value=False)
        self._pl_notify_box = ctk.CTkCheckBox(
            self._pl_fields_row,
            text=t("upload.pl_notify"),
            variable=self._pl_notify,
        )
        self._pl_notify_box.pack(side="left", padx=(12, 0))

    def _on_public_link_toggled(self) -> None:
        if self._pl_enabled.get():
            self._pl_fields_row.pack(fill="x", pady=(6, 0))
        else:
            self._pl_fields_row.pack_forget()

    # ---- file list helpers ----

    def _on_add(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.winfo_toplevel(),
            title=t("upload.add_files_dialog_title"),
        )
        for p in paths:
            self._add_file(Path(p))

    def _on_drop(self, event) -> None:
        # tkinterdnd2 packs paths with spaces in {curly braces}; use
        # the widget's tk.splitlist to parse correctly. Only files are added:
        # the desktop app does not upload folders (the web app does), and a
        # dropped folder used to vanish without a word.
        folder_dropped = False
        for raw in self._file_list_frame.tk.splitlist(event.data):
            path = Path(raw)
            if path.is_file():
                self._add_file(path)
            elif path.is_dir():
                folder_dropped = True
        if folder_dropped:
            self._toast(t("upload.folder_not_added"), kind="info")

    def _on_clear_files(self) -> None:
        self._files.clear()
        self._render_file_list()

    def _add_file(self, p: Path) -> None:
        if any(str(p) == str(q) for q in self._files):
            return
        self._files.append(p)
        self._render_file_list()

    def _render_file_list(self) -> None:
        for child in self._file_list_frame.winfo_children():
            child.destroy()
        if not self._files:
            # Re-create the empty-state label + re-bind its click (the
            # widget is destroyed and recreated on every render so the
            # binding from _build() doesn't carry over).
            self._empty_label = ctk.CTkLabel(
                self._file_list_frame,
                textvariable=self._empty_var,
                text_color="gray",
                cursor="hand2",
            )
            self._empty_label.bind("<Button-1>", lambda _e: self._on_add())
            self._empty_label.pack(pady=20)
            return
        for p in self._files:
            row = ctk.CTkFrame(self._file_list_frame, fg_color="transparent")
            row.pack(fill="x", padx=4, pady=2)
            ctk.CTkLabel(row, text=p.name, anchor="w").pack(side="left", fill="x", expand=True)
            # A file removed or renamed between picking and rendering must not
            # raise inside a Tk callback (which only crash.log would see).
            try:
                size_text = human_size(p.stat().st_size)
            except OSError:
                size_text = "?"
            ctk.CTkLabel(
                row,
                text=f"[{size_text}]",
                anchor="e",
                text_color="gray",
            ).pack(side="left", padx=(8, 8))
            ctk.CTkButton(
                row,
                text="✕",
                width=28,
                fg_color="gray",
                command=lambda path=p: self._remove_file(path),
            ).pack(side="right")

    def _remove_file(self, p: Path) -> None:
        self._files = [q for q in self._files if str(q) != str(p)]
        self._render_file_list()

    # ---- expiry + public-link collection ----

    def _collect_expiry(self) -> tuple[Optional[datetime], bool]:
        if self._never_var.get():
            return None, True
        try:
            hh = int(self._expiry_hour.get())
            mm = int(self._expiry_min.get())
            if not (0 <= hh < 24) or not (0 <= mm < 60):
                raise ValueError
        except ValueError:
            self._toast(t("upload.err_invalid_time_body"), kind="error")
            return None, False
        # The date field is free text: a typed 13.12.2026 raised out of the
        # button handler before anything was shown, and Create share silently
        # did nothing.
        try:
            d = self._expiry_date.get_date()
        except ValueError:
            self._toast(t("upload.err_invalid_date_body"), kind="error")
            return None, False
        # Interpreted in the zone this row is labelled with - the instance's,
        # matching ExpiryDialog and the web interface. A naive value here was
        # localised to the machine's zone on serialisation, so a laptop abroad
        # created shares that expired at a different instant than the one typed
        # (audit #2; the edit dialog was fixed in client-v1.3.0 and this half of
        # the same feature was not).
        chosen = datetime(d.year, d.month, d.day, hh, mm, tzinfo=display_timezone())
        return chosen, False

    def _collect_share_limit(self) -> tuple[Optional[int], bool]:
        """Return (limit, ok). limit=None means unlimited. ok=False
        means the user entered something that isn't a positive int."""
        raw = self._share_limit.get().strip()
        if not raw:
            return None, True
        try:
            n = int(raw)
            if n <= 0:
                raise ValueError
        except ValueError:
            self._toast(t("upload.err_invalid_limit_body"), kind="error")
            return None, False
        return n, True

    def _collect_public_link(self) -> tuple[Optional[dict], bool]:
        """Return ``(public_link_body, ok)``. ``None, True`` = no link wanted
        (section hidden by policy, or the box unticked); ``None, False`` = the
        limit field holds something that is not a positive integer, already
        reported. Returning a bare None for both used to make a typo in the
        limit silently create the share WITHOUT its public link, and a 0 or
        negative limit silently meant unlimited."""
        if self._pl_enabled is None or not self._pl_enabled.get():
            return None, True
        limit_str = self._pl_limit.get().strip()
        limit: Optional[int] = None
        if limit_str:
            try:
                limit = int(limit_str)
                if limit <= 0:
                    raise ValueError
            except ValueError:
                self._toast(t("upload.err_invalid_pl_limit_body"), kind="error")
                return None, False
        return {
            "password": self._pl_password.get().strip() or None,
            "download_limit": limit,
            "notify_on_download": self._pl_notify.get(),
        }, True

    # ---- submit + upload ----

    def _on_send(self) -> None:
        if not self._files:
            self._toast(t("upload.err_no_files_body"), kind="error")
            return
        public_link, ok = self._collect_public_link()
        if not ok:
            return  # _collect_public_link already showed an error toast
        # Staff must address the share (recipients or a public link). Clients
        # always submit to the company, so they only need files.
        if not self._is_client and not self.recipients.has_any() and public_link is None:
            self._toast(t("upload.err_no_recipients_body"), kind="error")
            return
        expires_at, never = self._collect_expiry()
        if not never and expires_at is None:
            return  # _collect_expiry already showed an error toast
        share_limit, ok = self._collect_share_limit()
        if not ok:
            return  # _collect_share_limit already showed an error toast

        self.send_btn.configure(state="disabled", text=t("upload.creating"))
        self.status_var.set(t("upload.creating_status"))

        kind = "inbound" if self._is_client else "outbound"
        rec_user_ids = [] if self._is_client else self.recipients.user_ids()
        rec_group_ids = [] if self._is_client else self.recipients.group_ids()
        # Read on the Tk thread: _create runs on a worker (ui/_async.py).
        subject = self.subject_var.get().strip() or None
        message = self.message_text.get("1.0", "end").strip() or None

        def _create():
            return api_pkg.create_share(
                self._api,
                kind=kind,
                recipient_user_ids=rec_user_ids,
                recipient_group_ids=rec_group_ids,
                subject=subject,
                message=message,
                expires_at=expires_at if not never else None,
                expires_at_never=never,
                download_limit=share_limit,
                public_link=public_link,
            )

        def _on_created(share: ShareResponse):
            if not alive(self):
                return  # panel torn down mid-create (C6)
            self._drill_in_to_progress(share)

        def _on_create_failed(exc):
            if not alive(self):
                return  # panel gone; nothing to restore (C6)
            self.send_btn.configure(state="normal", text=t("upload.send_btn"))
            msg = exc.localized() if hasattr(exc, "localized") else str(exc)
            self.status_var.set(t("upload.status_err", detail=msg))

        from ._async import run_in_background

        run_in_background(self._app_root, _create, on_done=_on_created, on_failed=_on_create_failed)

    # ---- drill-down to / from the upload-progress view ----

    def _drill_in_to_progress(self, share: ShareResponse) -> None:
        """Hide the form, pack a fresh UploadProgressView in its place, and
        run the uploads there. Mirrors ShareListPanel's detail drill-in.
        ``list(self._files)`` snapshots the selection so the later form reset
        (which clears self._files) doesn't mutate the view's list."""
        self._form_outer.pack_forget()
        self._progress_view = UploadProgressView(
            self,
            self._app_root,
            self._api,
            share,
            list(self._files),
            on_new_share=self._drill_out_to_form,
            on_view_outbox=self._on_view_outbox,
            flash=self._flash,
            notify_recipients=self._notify_default,
        )
        self._progress_view.pack(fill="both", expand=True)
        self._progress_view.start_uploads()

    def _drill_out_to_form(self) -> None:
        """Destroy the progress view, restore a cleared form."""
        if self._progress_view is not None:
            self._progress_view.destroy()
            self._progress_view = None
        self._form_outer.pack(fill="both", expand=True)
        self._reset_form_fields()
        self.send_btn.configure(state="normal", text=t("upload.send_btn"))
        self.status_var.set("")

    def _reset_form_fields(self) -> None:
        """Everything back to what a fresh form shows. The expiry, Never and
        the download limit were left out, so the next share silently carried
        the last one's - a one-time handover's limit of 1 refused every
        recipient after the first (the web app's Create another resets them)."""
        self.subject_var.set("")
        self.message_text.delete("1.0", "end")
        if self.recipients is not None:
            self.recipients.reset()
        self._files.clear()
        self._render_file_list()
        self._never_var.set(False)
        self._on_never_toggled()
        self._apply_expiry_default()
        self._share_limit.set("")
        if self._pl_enabled is not None:
            self._pl_enabled.set(False)
            self._on_public_link_toggled()
            self._pl_password.set("")
            self._pl_limit.set("")
            self._pl_notify.set(False)
