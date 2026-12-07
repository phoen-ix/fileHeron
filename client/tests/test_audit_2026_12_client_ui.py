"""Desktop-client UI findings of the 2026-12 audit (Tier 2), each pinned by the
test that would have caught it.

Runs on the Linux leg: nothing here imports a Tk widget. What a view decides
lives in tkinter-free helpers (ui/save_all.py, ui/share_format.py,
ui/signin.py, ui/upload_worker.py, ui/_async.py) and is tested by behaviour;
the wiring in the views is checked structurally, as the rest of the suite does.
"""

from __future__ import annotations

import ast
import json
import pathlib
import threading
import time
from datetime import datetime, timezone

import httpx
import pytest
import respx

from fileheron_client import i18n
from fileheron_client.api import ApiClient, ApiError
from fileheron_client.api import download_checkpoint as ck
from fileheron_client.models import FileInShareResponse, ShareListItem, ShareRecipientRef

SERVER = "https://files.example.com"
SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "fileheron_client"
BACKEND = SRC.parents[2] / "backend"


def _api() -> ApiClient:
    return ApiClient(SERVER, api_token="fh_xx_yy")


def _source(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def _method(rel: str, cls: str, name: str) -> ast.FunctionDef:
    tree = ast.parse(_source(rel))
    klass = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == cls)
    return next(n for n in klass.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _nested(fn: ast.FunctionDef, name: str) -> ast.FunctionDef:
    return next(n for n in ast.walk(fn) if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls(node: ast.AST) -> list[str]:
    """Every call in ``node``, unparsed - comments and docstrings never count."""
    return [ast.unparse(c) for c in ast.walk(node) if isinstance(c, ast.Call)]


def _statements(fn: ast.FunctionDef) -> list[str]:
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # the docstring
    return [ast.unparse(s) for s in body]


@pytest.fixture
def german():
    i18n.set_locale("de")
    try:
        yield
    finally:
        i18n.set_locale("en")


def _file(name: str, relative_dir: str | None = None, file_id: str | None = None) -> FileInShareResponse:
    return FileInShareResponse(
        id=file_id or f"id-{relative_dir}-{name}",
        original_filename=name,
        relative_dir=relative_dir,
        mime_type="application/octet-stream",
        size_bytes=1,
        state="clean",
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
    )


# --------------------------------------------------------------------------
# C2-08: uploads can be cancelled, end with the session, and closing asks
# --------------------------------------------------------------------------

TUS_URL = f"{SERVER}/uploads/"
UPLOAD_URL = f"{SERVER}/uploads/new-id"
INIT_URL = f"{SERVER}/api/uploads/init"


class _Tusd:
    """tusd behind nginx, keeping what each PATCH delivered. ``after_patch``
    runs once a chunk is stored - the moment a user's Cancel lands."""

    def __init__(self) -> None:
        self.offset = 0
        self.patches: list[int] = []
        self.after_patch = lambda: None

    def create(self, request: httpx.Request) -> httpx.Response:
        self.offset = 0
        return httpx.Response(201, headers={"Location": "/uploads/new-id"})

    def patch(self, request: httpx.Request) -> httpx.Response:
        sent_at = int(request.headers["Upload-Offset"])
        self.patches.append(sent_at)
        if sent_at != self.offset:
            return httpx.Response(409)
        self.offset += len(request.content)
        self.after_patch()
        return httpx.Response(204, headers={"Upload-Offset": str(self.offset)})

    def head(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"Upload-Offset": str(self.offset)})


@pytest.fixture
def tusd(monkeypatch):
    from fileheron_client.ui import upload_worker as uw

    monkeypatch.setattr(uw, "_direct_limit_bytes", 1)
    server = _Tusd()
    with respx.mock(assert_all_called=False) as router:
        server.router = router
        router.post(TUS_URL).mock(side_effect=server.create)
        router.patch(UPLOAD_URL).mock(side_effect=server.patch)
        router.head(UPLOAD_URL).mock(side_effect=server.head)
        server.terminate = router.delete(UPLOAD_URL).mock(return_value=httpx.Response(204))
        server.init = router.post(INIT_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "file_id": "fid-1",
                    "tus_endpoint": "/uploads/",
                    "upload_metadata_header": "fh_payload p,fh_sig s",
                    "expires_at": "2026-12-08T12:00:00",
                },
            )
        )
        yield server


def _drain() -> None:
    from fileheron_client.ui import _async

    while not _async._result_q.empty():
        callback, args = _async._result_q.get_nowait()
        callback(*args)


def _start(f: pathlib.Path, cancel: threading.Event | None = None) -> tuple[threading.Thread, dict]:
    """``start_upload`` as the views call it, minus Tk (run_with_progress never
    touches its root); the outcome lands in the dict once drained."""
    from fileheron_client.ui import upload_worker as uw

    out: dict = {}
    thread = uw.start_upload(
        None,
        _api(),
        share_id="s1",
        file_path=f,
        on_progress=lambda _p, _d, _t: None,
        on_done=lambda _p, file_id: out.__setitem__("done", file_id),
        on_failed=lambda _p, message: out.__setitem__("failed", message),
        cancel=cancel,
        on_cancelled=lambda p: out.__setitem__("cancelled", p),
    )
    return thread, out


def _upload(f: pathlib.Path, cancel: threading.Event | None = None) -> dict:
    thread, out = _start(f, cancel)
    thread.join(timeout=30)
    assert not thread.is_alive()
    _drain()
    return out


def _big(tmp_path: pathlib.Path) -> pathlib.Path:
    from fileheron_client import tus

    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * (3 * tus.DEFAULT_CHUNK))
    return f


def test_a_cancelled_upload_stops_after_the_chunk_on_the_wire(tmp_path, tusd):
    """Uploads took no stop signal: neither upload view had a Cancel, and a
    multi-GB transfer could only be ended by quitting the app."""
    from fileheron_client import tus
    from fileheron_client.ui import upload_worker as uw

    f = _big(tmp_path)
    cancel = threading.Event()
    tusd.after_patch = cancel.set

    out = _upload(f, cancel)

    assert out == {"cancelled": str(f)}, "a cancel is neither a success nor a failure"
    assert tusd.patches == [0], "it went on sending after the Cancel"
    assert tusd.offset == tus.DEFAULT_CHUNK
    assert (("s1", str(f))) not in uw._UNFINISHED, "a cancelled upload must not be continued by adding the file again"
    assert not uw.uploads_running()
    # Ended on the server too: its 'uploading' row held back the share's
    # announcement until the stale-upload sweep.
    assert tusd.terminate.call_count == 1
    assert tusd.terminate.calls.last.request.headers["Tus-Resumable"] == "1.0.0"


def test_a_cancel_stays_a_cancel_when_the_server_cannot_be_told(tmp_path, tusd):
    cancel = threading.Event()
    tusd.after_patch = cancel.set
    tusd.terminate.mock(side_effect=httpx.ConnectError("network is unreachable"))

    assert _upload(_big(tmp_path), cancel) == {"cancelled": str(tmp_path / "big.bin")}


def test_a_cancel_during_a_resume_creates_no_new_file(tmp_path, tusd):
    """The server no longer has the upload a Retry continues, and the user
    cancels meanwhile: no new file row may be created after the Cancel."""
    from fileheron_client.ui import upload_worker as uw

    f = _big(tmp_path)
    st = f.stat()
    uw._UNFINISHED[("s1", str(f))] = uw._Unfinished("fid-0", UPLOAD_URL, "k v", st.st_size, st.st_mtime_ns)
    cancel = threading.Event()

    def _gone(_request: httpx.Request) -> httpx.Response:
        cancel.set()
        return httpx.Response(404)

    tusd.router.head(UPLOAD_URL).mock(side_effect=_gone)

    assert _upload(f, cancel) == {"cancelled": str(f)}
    assert tusd.init.call_count == 0


def test_a_cancel_while_queued_for_a_slot_creates_no_file(tmp_path, tusd, monkeypatch):
    """Queued behind four running uploads, a cancelled one still waited for a
    slot - and then created its file row only to stop."""
    from fileheron_client.ui import _async
    from fileheron_client.ui import upload_worker as uw

    monkeypatch.setattr(uw, "_UPLOAD_SLOTS", threading.Semaphore(0))
    monkeypatch.setattr(_async, "SLOT_POLL_SECONDS", 0.01)
    cancel = threading.Event()
    thread, out = _start(_big(tmp_path), cancel)
    time.sleep(0.05)
    assert uw.uploads_running(), "a queued upload is running as far as closing the window goes"

    cancel.set()
    thread.join(timeout=5)

    assert not thread.is_alive(), "the cancel did not end the wait for a slot"
    _drain()
    assert list(out) == ["cancelled"]
    assert tusd.init.call_count == 0
    assert not uw.uploads_running()


def test_the_end_of_a_session_stops_its_uploads_and_keeps_them_resumable(tmp_path, tusd):
    """A sign-out left uploads running on their own connection, holding the
    upload slots the next person to sign in on that PC then waited for. Stopped
    with the session, the same file added to the same share again continues
    where it stopped instead of starting over."""
    from fileheron_client import tus
    from fileheron_client.ui import upload_worker as uw

    f = _big(tmp_path)
    tusd.after_patch = uw.stop_all_uploads

    assert _upload(f) == {"cancelled": str(f)}
    assert tusd.offset == tus.DEFAULT_CHUNK
    assert tusd.terminate.call_count == 0, "a stopped upload is kept, not ended"

    tusd.after_patch = lambda: None
    assert _upload(f) == {"done": "fid-1"}
    assert tusd.init.call_count == 1, "the file was created a second time"
    assert tusd.patches.count(0) == 1, "byte 0 was sent twice"
    assert tusd.offset == 3 * tus.DEFAULT_CHUNK


def test_the_session_teardown_stops_uploads():
    teardown = _method("ui/main_window.py", "MainWindow", "teardown")
    calls = _calls(teardown)
    assert "stop_all_uploads()" in calls
    assert "cancel_all_uploads()" not in calls


@pytest.mark.parametrize(
    "rel,cls,method,title",
    [
        ("ui/controller.py", "AppController", "_on_root_close", "app.close_while_uploading_title"),
        ("ui/settings_dialog.py", "SettingsOverlay", "_on_sign_out", "settings.sign_out_while_uploading_title"),
    ],
)
def test_closing_or_signing_out_asks_while_uploads_run(rel, cls, method, title):
    """Closing the window dropped every running upload without a word; signing
    out now ends them too, so both ask first."""
    fn = _method(rel, cls, method)
    guard = next(s for s in fn.body if isinstance(s, ast.If))
    test = ast.unparse(guard.test)
    assert test.startswith("uploads_running() and (not mb.confirm("), test
    assert title in test
    assert [ast.unparse(s) for s in guard.body] == ["return"]
    # Asked before anything is torn down.
    first_effect = fn.body.index(guard)
    assert all(isinstance(s, (ast.Expr, ast.ImportFrom, ast.Import)) for s in fn.body[:first_effect])


@pytest.mark.parametrize(
    "rel,cls,method",
    [
        ("ui/upload_progress_view.py", "UploadProgressView", "_start_one"),
        ("ui/add_files_dialog.py", "AddFilesDialog", "_start"),
    ],
)
def test_both_upload_views_can_cancel(rel, cls, method):
    call = next(
        c
        for c in ast.walk(_method(rel, cls, method))
        if isinstance(c, ast.Call) and ast.unparse(c.func) == "start_upload"
    )
    keywords = {k.arg: ast.unparse(k.value) for k in call.keywords}
    assert "cancel" in keywords
    assert keywords["on_cancelled"] == "self._on_one_cancelled"


def test_the_cancel_controls_set_the_running_uploads_events():
    view = _method("ui/upload_progress_view.py", "UploadProgressView", "_cancel_uploads")
    assert "row['cancel'].set()" in _calls(view)
    dialog = _method("ui/add_files_dialog.py", "AddFilesDialog", "_on_close_btn")
    assert "row['cancel'].set()" in _calls(dialog)
    init = _method("ui/add_files_dialog.py", "AddFilesDialog", "__init__")
    calls = _calls(init)
    # The window's X cancels like the button instead of hiding running uploads.
    assert "self._win.protocol('WM_DELETE_WINDOW', self._on_close_btn)" in calls
    close_btn = next(c for c in ast.walk(init) if isinstance(c, ast.Call) and "close_btn" in ast.unparse(c))
    assert "command=self._on_close_btn" in ast.unparse(close_btn)


def test_the_add_files_dialog_ends_with_its_share_page():
    """On the app root the dialog outlived the sign-out, its uploads and their
    registration running on with the ended session."""
    caller = _method("ui/share_detail_view.py", "ShareDetailView", "_add_files")
    assert any("owner=self" in c for c in _calls(caller) if c.startswith("AddFilesDialog("))
    init = _method("ui/add_files_dialog.py", "AddFilesDialog", "__init__")
    assert "owner.bind('<Destroy>', self._on_owner_gone, add='+')" in _calls(init)
    gone = _statements(_method("ui/add_files_dialog.py", "AddFilesDialog", "_on_owner_gone"))
    assert "self._finishing = True" in gone, "a late outcome must not register with the ended session"


# --------------------------------------------------------------------------
# C2-09: an exception in an async callback reaches crash.log
# --------------------------------------------------------------------------


class _Root:
    def __init__(self) -> None:
        self.scheduled: list = []
        self.reported: list = []

    def after(self, _ms, fn) -> None:
        self.scheduled.append(fn)

    def report_callback_exception(self, exc_type, exc, tb) -> None:
        self.reported.append((exc_type, exc, tb))


def test_a_failing_async_callback_reaches_the_crash_handler(monkeypatch):
    """The poll loop logged the exception to a logger that is silent by
    default and went on: a broken on_done left its view on the placeholder
    with nothing in crash.log, the console-less .exe's only post-mortem."""
    from fileheron_client.ui import _async

    _drain()
    monkeypatch.setattr(_async, "_polling_root", None)
    root = _Root()
    _async.init_async(root)
    boom = RuntimeError("render failed")
    ran: list[str] = []

    def _broken() -> None:
        raise boom

    _async._enqueue(_broken, ())
    _async._enqueue(lambda: ran.append("next"), ())
    root.scheduled.pop(0)()

    assert [(t, e) for t, e, _tb in root.reported] == [(RuntimeError, boom)]
    assert root.reported[0][2] is not None, "the traceback is what crash.log is for"
    assert ran == ["next"], "one bad callback must not stall the queue"


def test_a_crash_handler_that_raises_does_not_stop_the_poll_loop(monkeypatch):
    from fileheron_client.ui import _async

    _drain()
    monkeypatch.setattr(_async, "_polling_root", None)
    root = _Root()

    def _raises(*_a) -> None:
        raise OSError("disk full")

    root.report_callback_exception = _raises
    _async.init_async(root)
    _async._enqueue(lambda: 1 / 0, ())
    root.scheduled.pop(0)()
    assert root.scheduled, "the poll loop was not rescheduled"


# --------------------------------------------------------------------------
# C2-10: a mistyped date is reported, not swallowed
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel,cls,method,key",
    [
        ("ui/upload_panel.py", "UploadPanel", "_collect_expiry", "upload.err_invalid_date_body"),
        ("ui/expiry_dialog.py", "ExpiryDialog", "_on_ok", "expiry_dialog.err_invalid_date_body"),
    ],
)
def test_a_mistyped_expiry_date_is_reported(rel, cls, method, key):
    """The date field is free text: a typed 13.12.2026 raised ValueError out of
    the button handler, and Create share / OK silently did nothing."""
    fn = _method(rel, cls, method)
    guarded = [
        node
        for node in ast.walk(fn)
        if isinstance(node, ast.Try) and any("get_date()" in ast.unparse(s) for s in node.body)
    ]
    assert guarded, "get_date() is called outside a try"
    handler = guarded[0].handlers[0]
    assert ast.unparse(handler.type) == "ValueError"
    assert any(key in c for c in _calls(handler))
    assert isinstance(handler.body[-1], ast.Return)
    unguarded = [
        c
        for c in ast.walk(fn)
        if isinstance(c, ast.Call)
        and ast.unparse(c).endswith("get_date()")
        and not any(c in ast.walk(g) for g in guarded)
    ]
    assert not unguarded


# --------------------------------------------------------------------------
# C2-11: Add files keeps a partial failure open, with its reason
# --------------------------------------------------------------------------

DIALOG = "ui/add_files_dialog.py"


def test_add_files_shows_why_a_file_failed():
    fn = _method(DIALOG, "AddFilesDialog", "_on_one_failed")
    assert [a.arg for a in fn.args.args] == ["self", "path", "message"]
    label = next(c for c in ast.walk(fn) if isinstance(c, ast.Call) and ast.unparse(c.func) == "ctk.CTkLabel")
    assert "text=message" in ast.unparse(label)
    assert "row['remove'].grid(row=0, column=4, padx=(8, 0))" in _calls(fn), "the remove button comes back"


def test_add_files_stays_open_after_a_partial_failure():
    """One of three failed: the dialog closed with a green 'Added 2 file(s)'
    and the reason was discarded."""
    fn = _method(DIALOG, "AddFilesDialog", "_maybe_finish")
    branch = next(s for s in fn.body if isinstance(s, ast.If) and "self._failed" in ast.unparse(s.test))
    assert ast.unparse(branch.test) == "self._failed and (not self._cancelled)"
    assert isinstance(branch.body[-1], ast.Return)
    assert "self._close()" not in _calls(branch)
    assert any("add_files.status_some_failed" in ast.unparse(n) for n in ast.walk(branch))


def test_add_files_retries_only_what_has_not_gone_through():
    to_upload = _method(DIALOG, "AddFilesDialog", "_to_upload")
    assert "row['state'] != 'done'" in ast.unparse(to_upload)
    start = _method(DIALOG, "AddFilesDialog", "_start")
    assert _statements(start)[0] == "rows = self._to_upload()"
    loop = next(n for n in ast.walk(start) if isinstance(n, ast.For))
    assert ast.unparse(loop.iter) == "rows"
    # Every file that went through stays counted across rounds, for the one
    # registration when the dialog closes.
    assigned = [ast.unparse(t) for n in ast.walk(start) if isinstance(n, ast.Assign) for t in n.targets]
    assert "self._file_ids" not in assigned
    remove = _statements(_method(DIALOG, "AddFilesDialog", "_remove_row"))
    assert remove[0].startswith("if self._rows.get(key, {}).get('state') == 'done':")


def test_add_files_says_when_not_every_file_was_added():
    close = _method(DIALOG, "AddFilesDialog", "_close")
    finish = _nested(close, "_finish")
    src = ast.unparse(finish)
    assert "add_files.toast_added_some" in src
    flash = next(c for c in ast.walk(finish) if isinstance(c, ast.Call) and "toast_added_some" in ast.unparse(c))
    assert "kind='error'" in ast.unparse(flash)
    assert _statements(close)[0].startswith("if self._finishing:"), "registered once"


# --------------------------------------------------------------------------
# C2-12: a new share starts from a fresh expiry, Never and download limit
# --------------------------------------------------------------------------


def test_a_new_share_starts_from_the_default_expiry_and_no_limit():
    """An employee sent a one-time handover with download limit 1, clicked New
    share, and the next share to a whole team carried limit 1 too."""
    body = _statements(_method("ui/upload_panel.py", "UploadPanel", "_reset_form_fields"))
    for line in (
        "self._never_var.set(False)",
        "self._on_never_toggled()",
        "self._apply_expiry_default()",
        "self._share_limit.set('')",
    ):
        assert line in body, line
    assert body.index("self._never_var.set(False)") < body.index("self._on_never_toggled()")


def test_the_default_expiry_is_computed_now_not_at_sign_in():
    fn = _method("ui/upload_panel.py", "UploadPanel", "_apply_expiry_default")
    calls = _calls(fn)
    assert "datetime.now(tz=zone)" in calls
    assert "self._expiry_date.set_mindate(now.date())" in calls
    build = _method("ui/upload_panel.py", "UploadPanel", "_build_expiry_section")
    assert "self._apply_expiry_default()" in _calls(build), "one source for the first form and the next"


# --------------------------------------------------------------------------
# C2-13: a stale user-search answer cannot repaint the list
# --------------------------------------------------------------------------


def test_a_stale_user_search_answer_is_dropped():
    """'an' answering after 'anna' repainted the list under the 'anna' box, and
    the first row ticked was Andreas Meyer."""
    reload_fn = _method("ui/recipient_picker.py", "_InlineUserSearch", "_reload")
    body = _statements(reload_fn)
    assert body[body.index("self._seq += 1") + 1] == "mine = self._seq"
    for name in ("_done", "_failed"):
        guard = _nested(reload_fn, name).body[0]
        assert ast.unparse(guard.test) == "mine != self._seq or not alive(self)", name
        assert [ast.unparse(s) for s in guard.body] == ["return"]
    init = _statements(_method("ui/recipient_picker.py", "_InlineUserSearch", "__init__"))
    assert "self._seq = 0" in init


def test_group_badges_are_translated(german):
    src = _source("ui/recipient_picker.py")
    assert '"company inbox"' not in src and "member(s)" not in src
    assert i18n.t("recipient_picker.badge_members", n=3) == "3 Mitglied(er)"


# --------------------------------------------------------------------------
# C2-15: folder shares keep their folders
# --------------------------------------------------------------------------


def test_the_model_carries_the_folder():
    f = FileInShareResponse.model_validate(
        {
            "id": "f",
            "original_filename": "README.md",
            "relative_dir": "a/docs",
            "mime_type": "text/markdown",
            "size_bytes": 1,
            "state": "clean",
            "created_at": "2026-12-01T00:00:00Z",
        }
    )
    assert f.relative_dir == "a/docs"
    schema = BACKEND / "app" / "schemas" / "share.py"
    if not schema.is_file():
        pytest.skip("backend/ is not in this checkout")
    tree = ast.parse(schema.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FileInShareResponse")
    assert "relative_dir" in {n.target.id for n in cls.body if isinstance(n, ast.AnnAssign)}


def test_the_file_row_shows_the_folder():
    from fileheron_client.ui.share_format import file_label

    assert file_label(_file("README.md", "a/docs/")) == "a/docs/README.md"
    assert file_label(_file("README.md")) == "README.md"
    assert file_label(_file("cod\u202efdp.exe", "x\u202ey")) == "xy/codfdp.exe"


def test_save_all_recreates_the_folders(tmp_path):
    """a/README.md and b/README.md arrived as README.md and README (1).md side
    by side, with nothing to say which was which."""
    from fileheron_client.ui import save_all

    files = [_file("README.md", "a"), _file("README.md", "b"), _file("README.md"), _file("x.txt", "a/deep")]
    planned, rejected = save_all.plan(tmp_path, files)

    assert rejected == []
    assert [p.dest for p in planned] == [
        tmp_path / "a" / "README.md",
        tmp_path / "b" / "README.md",
        tmp_path / "README.md",
        tmp_path / "a" / "deep" / "x.txt",
    ]
    assert not any(p.resume for p in planned)


@pytest.mark.parametrize(
    "relative_dir,expected",
    [
        ("../../etc", "etc"),
        ("..\\..\\Windows", "Windows"),
        ("/abs/path", "abs/path"),
        ("C:\\Users", "C/Users"),
        ("a/./b/../c", "a/b/c"),
        ("CON/x", "_CON/x"),
        ("bin.part", "bin_part"),
        ("trailing. /dots...", "trailing/dots"),
        ("", ""),
    ],
)
def test_a_server_folder_cannot_leave_the_chosen_directory(tmp_path, relative_dir, expected):
    from fileheron_client.ui import save_all

    folder = save_all.folder_for(tmp_path, relative_dir)
    assert folder == (tmp_path / expected if expected else tmp_path)
    assert folder.resolve() == tmp_path.resolve() or tmp_path.resolve() in folder.resolve().parents


def test_a_folder_linked_out_of_the_directory_is_rejected_alone(tmp_path):
    from fileheron_client.ui import save_all

    base = tmp_path / "save"
    base.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (base / "evil").symlink_to(outside, target_is_directory=True)

    planned, rejected = save_all.plan(base, [_file("x.txt", "evil"), _file("y.txt")])

    assert rejected == ["evil/x.txt"]
    assert [p.dest for p in planned] == [base / "y.txt"]


def test_a_file_where_a_folder_goes_is_rejected_alone(tmp_path):
    from fileheron_client.ui import save_all

    (tmp_path / "docs").write_bytes(b"the user's own file called docs")
    planned, rejected = save_all.plan(tmp_path, [_file("a.txt", "docs"), _file("b.txt")])

    assert rejected == ["docs/a.txt"]
    assert [p.dest for p in planned] == [tmp_path / "b.txt"]


def test_a_top_level_file_does_not_take_a_folders_name(tmp_path):
    from fileheron_client.ui import save_all

    planned, _ = save_all.plan(tmp_path, [_file("a"), _file("x.txt", "A")])
    assert [p.dest for p in planned] == [tmp_path / "a (1)", tmp_path / "A" / "x.txt"]


def test_save_all_never_takes_a_name_in_use_in_a_folder(tmp_path):
    """Per folder exactly as at the top level: what is on disk there, the
    partials there and the downloads already queued there."""
    from fileheron_client.ui import save_all

    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "readme.md").write_bytes(b"mine")
    queued = tmp_path / "a" / "notes.txt"

    planned, _ = save_all.plan(tmp_path, [_file("README.md", "a"), _file("notes.txt", "a")], pending=[queued])

    assert [p.dest for p in planned] == [tmp_path / "a" / "README (1).md", tmp_path / "a" / "notes (1).txt"]
    assert (tmp_path / "a" / "readme.md").read_bytes() == b"mine"


def test_save_all_continues_its_own_partial_in_a_folder(tmp_path):
    from fileheron_client.ui import save_all

    mine = tmp_path / "a" / "big.bin"
    mine.parent.mkdir()
    ck.part_path(mine).write_bytes(b"x" * 10)
    ck.write(mine, ck.Checkpoint(file_id="f-big", total=50, etag=None, mode="single"))

    planned, _ = save_all.plan(
        tmp_path, [_file("big.bin", "a", file_id="f-big")], recorded={"f-big": {"dest": str(mine)}}
    )

    assert planned == [save_all.Planned("f-big", mine, True)]


def test_save_all_hands_the_plan_to_the_downloads():
    fn = _method("ui/share_detail_view.py", "ShareDetailView", "_save_all")
    calls = _calls(fn)
    assert "save_all.plan(base, downloadable, pending=pending, recorded=dlreg.load())" in calls
    assert "self._spawn_download(p.file_id, p.dest, resume=p.resume)" in calls
    loop = next(n for n in ast.walk(fn) if isinstance(n, ast.For))
    assert ast.unparse(loop.iter) == "planned"


def test_a_dropped_folder_is_reported():
    """Dropping a folder onto New share did nothing and said nothing."""
    fn = _method("ui/upload_panel.py", "UploadPanel", "_on_drop")
    branch = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and ast.unparse(n.test) == "folder_dropped")
    assert any("upload.folder_not_added" in c for c in _calls(branch))
    found = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and ast.unparse(n.test) == "path.is_file()")
    assert ast.unparse(found.orelse[0].test) == "path.is_dir()"


# --------------------------------------------------------------------------
# C2-16 / C1-11: a password session that must still enrol in 2FA is refused
# --------------------------------------------------------------------------


def _me(requires_2fa: bool) -> dict:
    return {
        "id": 7,
        "email": "e@example.com",
        "display_name": "E",
        "role": "employee",
        "locale": "en",
        "requires_2fa": requires_2fa,
    }


@respx.mock
def test_a_session_that_must_enrol_in_2fa_is_refused_and_ended():
    """The server lets such a session read /me and answers everything else
    with 403: the main window opened, and the Inbox, the Outbox and Create
    share all failed, with nothing saying where to enrol."""
    from fileheron_client.ui.signin import password_session_me

    respx.get(f"{SERVER}/api/account/me").mock(return_value=httpx.Response(200, json=_me(True)))
    logout = respx.post(f"{SERVER}/api/auth/logout").mock(return_value=httpx.Response(204))
    api = ApiClient(SERVER)
    api.set_access_token("at")

    with pytest.raises(ApiError) as caught:
        password_session_me(api)

    assert caught.value.code == "TWOFA_SETUP_REQUIRED"
    assert logout.call_count == 1, "the refused session must be ended on the server"
    text = caught.value.localized()
    assert "website" in text and "API token" in text


@respx.mock
def test_a_session_free_to_sign_in_gets_its_account():
    from fileheron_client.ui.signin import password_session_me

    respx.get(f"{SERVER}/api/account/me").mock(return_value=httpx.Response(200, json=_me(False)))
    logout = respx.post(f"{SERVER}/api/auth/logout").mock(return_value=httpx.Response(204))
    api = ApiClient(SERVER)
    api.set_access_token("at")

    assert password_session_me(api).id == 7
    assert logout.call_count == 0


def test_only_password_sign_ins_are_checked_for_enrolment():
    """An API token is exempt from the gate: refusing it would lock out the
    one sign-in that works."""
    tree = ast.parse(_source("ui/login_window.py"))
    calls = [ast.unparse(c) for c in ast.walk(tree) if isinstance(c, ast.Call)]
    assert calls.count("password_session_me(api)") == 2, "the password and the second-factor step"
    assert calls.count("api_pkg.me(api)") == 1, "the API-token path"


# --------------------------------------------------------------------------
# C2-17: states, filters and URL errors in the user's language
# --------------------------------------------------------------------------


def _backend_enum(rel: str, name: str) -> set[str]:
    path = BACKEND / "app" / "models" / rel
    if not path.is_file():
        pytest.skip("backend/ is not in this checkout")
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
    return {n.value.value for n in cls.body if isinstance(n, ast.Assign)}


def _pill_tones() -> set[str]:
    tree = ast.parse(_source("ui/widgets.py"))
    node = next(n for n in tree.body if isinstance(n, ast.AnnAssign) and ast.unparse(n.target) == "_PILL_COLOURS")
    return {k.value for k in node.value.keys}


def test_every_share_and_file_state_has_a_label_and_a_colour():
    from fileheron_client.ui import share_format

    assert set(share_format._SHARE_STATES) == _backend_enum("share.py", "ShareState")
    assert set(share_format._FILE_STATES) == _backend_enum("file.py", "FileState")
    tones = _pill_tones()
    for state, (key, tone) in {**share_format._SHARE_STATES, **share_format._FILE_STATES}.items():
        assert i18n.has(key), state
        assert tone in tones, f"{state} would fall back to the neutral grey pill"


def test_the_state_filter_can_select_every_state():
    """A share awaiting approval was missing from the Outbox under the default
    Active filter, and no filter could select it."""
    from fileheron_client.ui.share_format import STATE_FILTERS

    values = [value for _key, value in STATE_FILTERS]
    assert values[0] == "active", "the lists open on Active"
    assert set(values) == {"", *_backend_enum("share.py", "ShareState")}
    assert len(values) == len(set(values))
    panel = _source("ui/share_list_panel.py")
    assert "STATE_FILTERS" in panel and "_STATE_FILTER_KEYS" not in panel


def test_states_read_in_the_users_language(german):
    from fileheron_client.ui.share_format import file_pill, recipient_text, share_state

    assert share_state("pending_approval") == ("Wartet auf Genehmigung", "pending")
    assert share_state("rejected")[0] == "Abgelehnt"
    uploading = _file("x.bin").model_copy(update={"state": "uploading"})
    assert file_pill(uploading) == ("Wird hochgeladen", "warn")
    assert file_pill(_file("x.bin").model_copy(update={"state": "ready_unscanned"}))[0] == "Wird geprüft"
    assert recipient_text(ShareRecipientRef(kind="company", id=0, label="Company")) == "Unternehmen"
    assert share_state("brand_new")[0] == "brand_new", "an unknown state still shows something"


def test_the_list_and_the_share_page_use_the_translated_states():
    for rel in ("ui/share_list_panel.py", "ui/share_detail_view.py"):
        tree = ast.parse(_source(rel))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        assert "share_state" in names, rel
    detail_calls = _calls(ast.parse(_source("ui/share_detail_view.py")))
    assert any(c.startswith("file_pill(") for c in detail_calls)


def test_a_server_url_error_is_in_the_users_language(german):
    from fileheron_client.config import normalize_server_url

    with pytest.raises(ValueError, match="https://") as caught:
        normalize_server_url("http://files.example.com")
    assert "muss" in str(caught.value)
    with pytest.raises(ValueError) as caught:
        normalize_server_url("https://user:pw@files.example.com")
    assert "Benutzernamen" in str(caught.value)


# --------------------------------------------------------------------------
# Side observation: the party filter keys on the person, not the name
# --------------------------------------------------------------------------


def _item(sender: tuple[int, str, str] | None = None, recipients: list[tuple[int, str]] = ()) -> ShareListItem:
    return ShareListItem.model_validate(
        {
            "id": "s",
            "kind": "outbound",
            "state": "active",
            "created_at": "2026-12-01T00:00:00Z",
            "created_by_id": 1,
            "file_count": 1,
            "total_size_bytes": 1,
            "sender": None if sender is None else {"id": sender[0], "display_name": sender[1], "email": sender[2]},
            "recipients": [{"kind": "user", "id": i, "label": label} for i, label in recipients],
        }
    )


def test_two_senders_with_one_name_stay_two_filter_entries():
    """The menu mapped each NAME to an id: two colleagues called Anna Schmidt
    became two identical entries that both filtered on the one seen last."""
    from fileheron_client.ui.share_format import party_options

    items = [
        _item(sender=(3, "Anna Schmidt", "anna@a.example")),
        _item(sender=(9, "Anna Schmidt", "anna@b.example")),
        _item(sender=(5, "Bernd", "b@x.example")),
    ]
    assert party_options(items, "inbox") == {
        "Anna Schmidt (anna@a.example)": 3,
        "Anna Schmidt (anna@b.example)": 9,
        "Bernd": 5,
    }


def test_two_recipients_with_one_name_stay_two_filter_entries():
    from fileheron_client.ui.share_format import party_options

    items = [_item(recipients=[(9, "Anna"), (3, "Anna")]), _item(recipients=[(4, "Carl"), (3, "Anna")])]
    assert party_options(items, "outbox") == {"Anna (1)": 3, "Anna (2)": 9, "Carl": 4}


def test_the_party_menu_keeps_the_selected_person():
    fn = _method("ui/share_list_panel.py", "ShareListPanel", "_rebuild_party_options")
    body = _statements(fn)
    assert body[0] == "current = self._party_id_by_label.get(self.party_var.get())"
    assert "options = party_options(self._items, self._box)" in body


# --------------------------------------------------------------------------
# C2-18: a sign-in writes only the fields it changes
# --------------------------------------------------------------------------


def test_a_sign_in_keeps_what_settings_saved_meanwhile(tmp_config_dir):
    """Diagnostics switched on in Settings was switched off again by the next
    sign-in, which saved the copy of config.json read at startup."""
    from fileheron_client import config

    config.save_config(config.ClientConfig(server_url="https://old.example.com"))
    startup = config.load_config()
    config.update_config(enable_diagnostic_logging=True)  # Settings

    config.update_config(server_url="https://files.example.com", auth_kind="api_token")  # sign-in

    on_disk = json.loads(config.config_path().read_text(encoding="utf-8"))
    assert on_disk["enable_diagnostic_logging"] is True
    assert on_disk["server_url"] == "https://files.example.com"
    assert startup.enable_diagnostic_logging is False
    with pytest.raises(TypeError):
        config.update_config(no_such_field=1)


@pytest.mark.parametrize("rel", ["ui/login_window.py", "ui/controller.py", "ui/settings_dialog.py"])
def test_no_ui_writer_saves_a_whole_config_copy(rel):
    calls = _calls(ast.parse(_source(rel)))
    assert not [c for c in calls if c.startswith("save_config(")], rel
    assert any(c.startswith("update_config(") for c in calls), rel


def test_the_sign_in_writes_its_own_fields():
    done = _method("ui/login_window.py", "LoginOverlay", "_done")
    assert "update_config(**signed_in)" in _calls(done)


# --------------------------------------------------------------------------
# C2-20: a queued transfer stops at once
# --------------------------------------------------------------------------


class _Stopped(Exception):
    pass


def test_a_queued_transfer_stops_without_waiting_for_a_slot(monkeypatch):
    """A cancelled download queued behind two multi-GB transfers read
    'Cancelling...' for hours, then took a slot only to stop."""
    from fileheron_client.ui import _async

    monkeypatch.setattr(_async, "SLOT_POLL_SECONDS", 0.01)
    slots = threading.BoundedSemaphore(1)
    slots.acquire()  # a long transfer holds the only slot
    stop = threading.Event()
    outcome: list[str] = []

    def _raise_if_stopped() -> None:
        if stop.is_set():
            raise _Stopped

    def _queued() -> None:
        try:
            with _async.transfer_slot(slots, _raise_if_stopped):
                outcome.append("ran")
        except _Stopped:
            outcome.append("stopped")

    worker = threading.Thread(target=_queued, daemon=True)
    worker.start()
    time.sleep(0.05)
    stop.set()
    worker.join(timeout=2)

    assert not worker.is_alive(), "still waiting for the slot"
    assert outcome == ["stopped"]
    slots.release()
    assert slots.acquire(blocking=False), "a stopped wait must not take the slot"


def test_a_transfer_slot_is_released_however_the_transfer_ends():
    from fileheron_client.ui import _async

    slots = threading.BoundedSemaphore(1)
    with pytest.raises(RuntimeError), _async.transfer_slot(slots, lambda: None):
        assert not slots.acquire(blocking=False)
        raise RuntimeError("transfer failed")
    assert slots.acquire(blocking=False)


def test_downloads_wait_for_their_slot_stoppably():
    worker = _nested(_method("ui/share_detail_view.py", "ShareDetailView", "_spawn_download"), "_do")
    withs = [ast.unparse(item.context_expr) for n in ast.walk(worker) if isinstance(n, ast.With) for item in n.items]
    assert "transfer_slot(_FILE_SLOTS, _stopped)" in withs
    assert "_FILE_SLOTS" not in withs


# --------------------------------------------------------------------------
# C2-21: Settings opens on the account as it is now
# --------------------------------------------------------------------------


def test_a_language_change_reaches_the_next_settings_overlay():
    """The picker was built from the sign-in /me: after a switch to German it
    showed English again, and 'Auto' PATCHed 'en' back."""
    lang = _method("ui/settings_dialog.py", "SettingsOverlay", "_on_language")
    assert "self._on_me_changed(updated)" in _calls(_nested(lang, "_done"))
    opener = _method("ui/main_window.py", "MainWindow", "_open_settings")
    overlay = next(c for c in ast.walk(opener) if isinstance(c, ast.Call) and ast.unparse(c.func) == "SettingsOverlay")
    assert {k.arg: ast.unparse(k.value) for k in overlay.keywords}["on_me_changed"] == "self._on_me_changed"
    assert _statements(_method("ui/main_window.py", "MainWindow", "_on_me_changed")) == ["self._me = me"]


def test_settings_reads_diagnostics_from_the_file():
    init = _method("ui/settings_dialog.py", "SettingsOverlay", "__init__")
    assert "self._cfg" not in ast.unparse(init)
    toggled = _method("ui/settings_dialog.py", "SettingsOverlay", "_on_diag_toggled")
    assert "update_config(enable_diagnostic_logging=bool(self._diag_switch.get()))" in _calls(toggled)


# --------------------------------------------------------------------------
# Side observation: Never greys the whole expiry in Edit expiry
# --------------------------------------------------------------------------


def test_never_disables_the_time_as_well_as_the_date():
    fn = _method("ui/expiry_dialog.py", "ExpiryDialog", "_on_never_toggled")
    loop = next(n for n in ast.walk(fn) if isinstance(n, ast.For))
    assert ast.unparse(loop.iter) == "(self._date, self._hour_entry, self._minute_entry)"


def test_the_new_helpers_stay_tkinter_free():
    for rel in ("ui/save_all.py", "ui/share_format.py", "ui/signin.py"):
        tree = ast.parse(_source(rel))
        imported = {
            (n.module or "") if isinstance(n, ast.ImportFrom) else a.name
            for n in ast.walk(tree)
            if isinstance(n, (ast.Import, ast.ImportFrom))
            for a in n.names
        }
        assert not any("tkinter" in m or m in {".widgets", "widgets"} for m in imported), rel


# --------------------------------------------------------------------------
# Handed over by group J: the share page's half of C1-05 and of the orphaned
# partial (side observation)
# --------------------------------------------------------------------------


def test_the_share_page_passes_the_listed_size_to_the_download():
    """Without the size the downloader probes `bytes=1-1`, which an older
    server charged on a 0- or 1-byte file: a download_limit=1 share's only
    unit, before the real GET (C1-05)."""
    render = ast.unparse(_method("ui/share_detail_view.py", "ShareDetailView", "_render_files"))
    assert "'size_bytes': f.size_bytes" in render
    spawn = _method("ui/share_detail_view.py", "ShareDetailView", "_spawn_download")
    assert "size_bytes = row['size_bytes'] if row is not None else None" in _statements(spawn)
    call = next(
        c
        for c in ast.walk(_nested(spawn, "_do"))
        if isinstance(c, ast.Call) and "download_file_resumable" in ast.unparse(c.func)
    )
    assert {k.arg: ast.unparse(k.value) for k in call.keywords}["size_bytes"] == "size_bytes"


def test_a_partial_of_a_file_no_longer_downloadable_can_be_discarded():
    """A file deleted or quarantined after its download was paused: the row had
    no button at all, the partial stayed in the user's folder and its registry
    row was never pruned."""
    fn = _method("ui/share_detail_view.py", "ShareDetailView", "_init_row_actions")
    assert "entry = dlreg.get(file_id)" in _statements(fn)
    branch = next(
        n for n in fn.body if isinstance(n, ast.If) and ast.unparse(n.test) == "entry and (not row['downloadable'])"
    )
    calls = _calls(branch)
    assert "dlckpt.owns_partial(dest, file_id)" in calls
    assert "self._set_actions_resumable(file_id, interrupted=True, resumable=False)" in calls
    assert "dlreg.remove(file_id)" in calls
    actions = _method("ui/share_detail_view.py", "ShareDetailView", "_set_actions_resumable")
    gated = next(n for n in ast.walk(actions) if isinstance(n, ast.If) and ast.unparse(n.test) == "resumable")
    assert any("share_detail.resume_btn" in c for c in _calls(gated))
    ungated = [c for c in ast.walk(actions) if isinstance(c, ast.Call) and "resume_btn" in ast.unparse(c)]
    assert all(any(c is n for n in ast.walk(gated)) for c in ungated)
