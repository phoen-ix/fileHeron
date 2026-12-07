"""Desktop-client findings of the 2026-12 audit, each pinned by the test that
would have caught it.

Runs on the Linux leg: nothing here imports a Tk widget. What a view decides is
factored into tkinter-free helpers and tested by behaviour; the wiring in the
views is checked structurally, as the rest of the suite does.
"""

from __future__ import annotations

import ast
import pathlib
import ssl

import httpx
import pytest
import respx

from fileheron_client.api import ApiClient, ApiError
from fileheron_client.api import download_checkpoint as ck
from fileheron_client.api import download_resumable as dr
from fileheron_client.safe_path import safe_join

SERVER = "https://files.example.com"
SRC = pathlib.Path(__file__).resolve().parents[1] / "src" / "fileheron_client"
DATA = bytes((i % 251) for i in range(50))
ETAG = '"abc-50"'
URL = f"{SERVER}/api/files/fid/download"


def _api() -> ApiClient:
    return ApiClient(SERVER, api_token="fh_xx_yy")


def _serve(request: httpx.Request) -> httpx.Response:
    """A range-capable file route: 206 for a range, 200 for the whole body."""
    rng = request.headers.get("range")
    if not rng:
        return httpx.Response(200, content=DATA, headers={"ETag": ETAG})
    a_s, b_s = rng.split("=", 1)[1].split("-", 1)
    a, b = int(a_s), min(int(b_s) if b_s else len(DATA) - 1, len(DATA) - 1)
    return httpx.Response(
        206,
        content=DATA[a : b + 1],
        headers={"Content-Range": f"bytes {a}-{b}/{len(DATA)}", "ETag": ETAG},
    )


def _code(rel: str) -> str:
    """Source without comment lines - a comment must never satisfy a structural check."""
    text = (SRC / rel).read_text(encoding="utf-8")
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _method_source(rel: str, cls: str, name: str) -> str:
    source = (SRC / rel).read_text(encoding="utf-8")
    tree = ast.parse(source)
    klass = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    fn = next(n for n in klass.body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(source, fn) or ""


# --------------------------------------------------------------------------
# C2-01 / C1-01: Save all never replaces a file the folder already holds
# --------------------------------------------------------------------------


@respx.mock
def test_save_all_keeps_a_file_the_folder_already_holds(tmp_path):
    """The batch de-duplicated only against itself, and the finished .part is
    moved with os.replace - so another sender's invoice.pdf in Downloads was
    replaced in place, with no prompt and no Recycle Bin copy."""
    respx.get(URL).mock(side_effect=_serve)
    theirs = tmp_path / "Invoice.pdf"
    theirs.write_bytes(b"someone else's invoice")

    dest = safe_join(tmp_path, "invoice.pdf", ck.names_in_use(tmp_path))
    dr.download_file_resumable(_api(), "fid", dest=dest, connections=1)

    assert theirs.read_bytes() == b"someone else's invoice"
    assert dest.name == "invoice (1).pdf"
    assert dest.read_bytes() == DATA


def test_a_name_a_partial_download_will_finish_as_is_in_use(tmp_path):
    (tmp_path / "Vertrag.pdf.part").write_bytes(b"a browser's download in progress")
    (tmp_path / "plan.xlsx.fhdownload").write_text("{}", encoding="utf-8")
    used = ck.names_in_use(tmp_path)
    assert safe_join(tmp_path, "Vertrag.pdf", used).name == "Vertrag (1).pdf"
    assert safe_join(tmp_path, "plan.xlsx", used).name == "plan (1).xlsx"
    assert safe_join(tmp_path, "new.txt", used).name == "new.txt"


def test_a_name_a_queued_download_will_take_is_in_use(tmp_path):
    """A download queued behind the two file slots has nothing on disk yet, so
    Save all on a second share handed its name out again: run one after the
    other, the second os.replace()d the first finished file - for good on a
    download_limit=1 share."""
    queued = [tmp_path / "Rechnung.pdf", tmp_path / "elsewhere" / "Plan.xlsx"]
    used = ck.names_in_use(tmp_path, queued)
    assert safe_join(tmp_path, "rechnung.pdf", used).name == "rechnung (1).pdf"
    assert safe_join(tmp_path, "Plan.xlsx", used).name == "Plan.xlsx", "queued for another folder"


def test_save_all_continues_only_a_partial_this_client_recorded(tmp_config_dir):
    """A paused file is continued where its partial is, not started again
    beside it - but only a partial the registry (in the config folder) says
    this client made. Save all trusted any .fhdownload in the folder, and it
    saves the names the sender chose: a sender delivered
    `Vertrag.pdf.fhdownload` (naming a file of theirs) and `Vertrag.pdf.part`,
    and a later Save all into that folder continued their file into
    Vertrag.pdf, over the recipient's own."""
    from fileheron_client import downloads_registry as reg

    folder = tmp_config_dir / "Downloads"
    folder.mkdir()
    mine = folder / "a.bin"
    ck.part_path(mine).write_bytes(b"x" * 10)
    ck.write(mine, ck.Checkpoint(file_id="f-a", total=50, etag=ETAG, mode="single"))
    reg.upsert("f-a", dest=str(mine), filename="a.bin", total=50, bytes_done=10, status=reg.PAUSED)
    planted = folder / "Vertrag.pdf"
    planted.write_bytes(b"the recipient's own contract")
    ck.part_path(planted).write_bytes(b"the sender's bytes")
    ck.write(planted, ck.Checkpoint(file_id="f-evil", total=50, etag=None, mode="single"))
    gone = folder / "b.bin"  # recorded, but its partial was deleted since
    reg.upsert("f-b", dest=str(gone), filename="b.bin", total=50, status=reg.PAUSED)
    elsewhere = tmp_config_dir / "Other" / "c.bin"
    elsewhere.parent.mkdir()
    ck.part_path(elsewhere).write_bytes(b"y")
    ck.write(elsewhere, ck.Checkpoint(file_id="f-c", total=50, etag=ETAG, mode="single"))
    reg.upsert("f-c", dest=str(elsewhere), filename="c.bin", total=50, status=reg.PAUSED)

    assert ck.partials_by_file(folder, reg.load()) == {"f-a": mine}


def test_a_file_named_like_a_bare_sidecar_breaks_nothing(tmp_path):
    """A file named exactly `.fhdownload` made the folder scan raise
    ValueError before Save all's per-file loop, so every Save all into that
    folder did nothing at all - and one earlier Save all of a sender's share
    could leave it there."""
    (tmp_path / ".fhdownload").write_text("{}", encoding="utf-8")
    (tmp_path / ".part").write_bytes(b"")
    mine = tmp_path / "a.bin"
    ck.part_path(mine).write_bytes(b"x")
    ck.write(mine, ck.Checkpoint(file_id="f-a", total=50, etag=ETAG, mode="single"))

    assert ck.partials_by_file(tmp_path, {"f-a": {"dest": str(mine)}}) == {"f-a": mine}
    assert safe_join(tmp_path, "new.txt", ck.names_in_use(tmp_path)).name == "new.txt"


@pytest.mark.parametrize(
    "raw,saved",
    [
        ("Vertrag.pdf.fhdownload", "Vertrag.pdf_fhdownload"),
        ("Rechnung.pdf.PART", "Rechnung.pdf_PART"),
        (".fhdownload", "_fhdownload"),
        ("x.part. ", "x_part"),
    ],
)
def test_a_saved_name_never_ends_like_a_sidecar(raw, saved):
    """The sidecars are the downloader's own names beside a download: a
    `<name>.fhdownload` checkpoint, and `<name>.part`, the partial of a
    download of `<name>` that may still be queued. Save all saved the names
    the sender chose unchanged."""
    from fileheron_client.safe_path import safe_download_leaf

    assert safe_download_leaf(raw) == saved


@pytest.mark.parametrize("connections", [1, 4])
@respx.mock
def test_a_download_never_replaces_a_file_that_took_its_name(tmp_path, ten_byte_segments, connections):
    """The finished .part was moved with os.replace over whatever had the name
    by then. Only the save dialog asks before replacing; a name Save all chose
    was free when it chose it, and a file that took it since stays - the
    download goes beside it."""
    dest = tmp_path / "Rechnung.pdf"

    def _another_program_saves_meanwhile(request: httpx.Request) -> httpx.Response:
        if request.headers.get("range") != "bytes=1-1" and not dest.exists():
            dest.write_bytes(b"saved by another program meanwhile")
        return _serve(request)

    respx.get(URL).mock(side_effect=_another_program_saves_meanwhile)
    saved = dr.download_file_resumable(_api(), "fid", dest=dest, connections=connections)

    assert dest.read_bytes() == b"saved by another program meanwhile"
    assert saved == tmp_path / "Rechnung (1).pdf"
    assert saved.read_bytes() == DATA
    assert not ck.part_path(dest).exists() and not ck.ckpt_path(dest).exists()


@respx.mock
def test_a_replacement_the_save_dialog_confirmed_still_happens(tmp_path):
    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "Rechnung.pdf"
    dest.write_bytes(b"the old copy the user chose to replace")

    assert dr.download_file_resumable(_api(), "fid", dest=dest, connections=1, overwrite=True) == dest
    assert dest.read_bytes() == DATA


@respx.mock
def test_a_part_file_no_checkpoint_claims_is_never_deleted(tmp_path):
    """Firefox keeps an in-progress download as `<name>.part`. The downloader
    took any lone .part for its own stale leftover and deleted it."""
    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "Vertrag.pdf"
    foreign = ck.part_path(dest)
    foreign.write_bytes(b"a browser's download in progress")

    with pytest.raises(ApiError) as ei:
        dr.download_file_resumable(_api(), "fid", dest=dest, connections=1)

    assert ei.value.code == "DOWNLOAD_NAME_IN_USE"
    assert foreign.read_bytes() == b"a browser's download in progress"
    assert not dest.exists()


@respx.mock
def test_another_files_paused_partial_is_not_discarded(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "SEGMENT_THRESHOLD", 10)
    monkeypatch.setattr(dr, "SEGMENT_SIZE", 10)
    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "report.pdf"
    ck.part_path(dest).write_bytes(b"paused bytes of another file")
    ck.write(dest, ck.Checkpoint(file_id="other", total=900, etag='"o"', mode="single"))

    with pytest.raises(ApiError) as ei:
        dr.download_file_resumable(_api(), "fid", dest=dest, connections=4)

    assert ei.value.code == "DOWNLOAD_NAME_IN_USE"
    assert ck.part_path(dest).read_bytes() == b"paused bytes of another file"
    assert ck.read(dest).file_id == "other"


@respx.mock
def test_this_files_own_stale_partial_is_still_replaced(tmp_path):
    """The rule narrows what is discarded, not whether: this file's own partial
    of an older version still makes way for a fresh download."""
    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "out.bin"
    ck.part_path(dest).write_bytes(b"OLD")
    ck.write(dest, ck.Checkpoint(file_id="fid", total=50, etag='"stale"', mode="single"))
    lone = tmp_path / "lone.bin"
    ck.write(lone, ck.Checkpoint(file_id="fid", total=50, etag=ETAG, mode="single"))

    dr.download_file_resumable(_api(), "fid", dest=dest, connections=1)
    dr.download_file_resumable(_api(), "fid", dest=lone, connections=1)

    assert dest.read_bytes() == DATA and lone.read_bytes() == DATA
    assert not ck.ckpt_path(dest).exists() and not ck.ckpt_path(lone).exists()


def test_discard_keeps_the_checkpoint_while_the_partial_is_locked(tmp_path, monkeypatch):
    """A .part an on-access scanner still holds survives the discard; without
    its checkpoint it would look like somebody else's file from then on."""
    dest = tmp_path / "x.bin"
    ck.part_path(dest).write_bytes(b"partial")
    ck.write(dest, ck.Checkpoint(file_id="fid", total=50, etag=ETAG, mode="single"))
    real_unlink = pathlib.Path.unlink

    def _unlink(self, missing_ok=False):
        if self.name.endswith(ck.PART_SUFFIX):
            raise PermissionError(32, "The process cannot access the file")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(pathlib.Path, "unlink", _unlink)
    monkeypatch.setattr(ck, "_RETRY_DELAYS_SEC", (0,))
    ck.discard(dest)

    assert ck.part_path(dest).exists()
    assert ck.read(dest) is not None


def test_only_this_files_partial_counts_as_resumable(tmp_path):
    dest = tmp_path / "x.bin"
    assert not ck.owns_partial(dest, "fid")
    ck.part_path(dest).write_bytes(b"p")
    assert not ck.owns_partial(dest, "fid"), "a .part no checkpoint claims is not ours"
    ck.write(dest, ck.Checkpoint(file_id="other", total=5, etag=None, mode="single"))
    assert not ck.owns_partial(dest, "fid")
    ck.write(dest, ck.Checkpoint(file_id="fid", total=5, etag=None, mode="single"))
    assert ck.owns_partial(dest, "fid")


def test_save_all_seeds_its_names_from_the_folder():
    import textwrap

    body = _method_source("ui/share_detail_view.py", "ShareDetailView", "_save_all")
    # The names are chosen in ui/save_all.py (per folder since C2-15), from
    # what each folder holds and what is queued - see the behaviour tests in
    # test_audit_2026_12_client_ui.py.
    assert "save_all.plan(base, downloadable, pending=pending, recorded=dlreg.load())" in body
    plan = (SRC / "ui" / "save_all.py").read_text(encoding="utf-8")
    assert "dlckpt.names_in_use(folder, pending)" in plan, "the batch must not start from an empty name set"
    assert "dlckpt.partials_by_file(folder, recorded)" in plan
    assert "set()" not in body
    fn = ast.parse(textwrap.dedent(body)).body[0]
    locked = next(
        n for n in ast.walk(fn) if isinstance(n, ast.With) and ast.unparse(n.items[0].context_expr) == "_IN_FLIGHT_LOCK"
    )
    assert [ast.unparse(s) for s in locked.body] == ["pending = [running.dest for running in _IN_FLIGHT.values()]"]


def test_only_the_save_dialog_lets_a_download_replace_a_file():
    one = _method_source("ui/share_detail_view.py", "ShareDetailView", "_download_one")
    assert "self._spawn_download(file_id, dest, overwrite=dest.exists())" in one
    for method in ("_save_all", "_resume_download"):
        assert "overwrite" not in _method_source("ui/share_detail_view.py", "ShareDetailView", method), method
    worker = _nested("ui/share_detail_view.py", "ShareDetailView", "_spawn_download", "_do")
    assert "overwrite=overwrite" in worker
    assert "return str(saved)" in worker, "the outcome must name where the file went"


def test_the_view_offers_resume_only_for_this_files_partial():
    for method in ("_init_row_actions", "_spawn_download", "_discard_download"):
        body = _method_source("ui/share_detail_view.py", "ShareDetailView", method)
        assert "dlckpt.owns_partial(" in body, method
        assert "dlckpt.read(" not in body, f"{method} still accepts any checkpoint"


def test_discard_deletes_only_this_files_own_partial():
    """Pause while queued raises before the name check, so a download whose
    name holds Firefox's Vertrag.pdf.part was offered Resume and Discard - and
    Discard deleted Firefox's partial."""
    import textwrap

    fn = ast.parse(
        textwrap.dedent(_method_source("ui/share_detail_view.py", "ShareDetailView", "_discard_download"))
    ).body[0]
    guard = next(
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.If) and [ast.unparse(s) for s in n.body] == ["dlckpt.discard(dest)"]
    )
    assert ast.unparse(guard.test) == "dest is not None and dlckpt.owns_partial(dest, file_id)"


# --------------------------------------------------------------------------
# C1-02: one segmented download pays the share's budget once
# --------------------------------------------------------------------------


class _PaidMarkRoute:
    """routers/files.py's budget rule: a ranged GET other than the `bytes=1-1`
    probe reads the paid mark when it arrives and pays unless it is set; the
    paying request sets the mark just before it answers. The barrier holds each
    payer until `wave` of them have read the mark (or a short timeout), which
    is the race - siblings reading before the first one marks - made
    deterministic."""

    def __init__(self, wave: int) -> None:
        import threading

        self.charges = 0
        self._paid = False
        self._lock = threading.Lock()
        self._barrier = threading.Barrier(wave, timeout=0.3)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        import threading

        if request.headers.get("range") != "bytes=1-1":
            with self._lock:
                paid = self._paid
            if not paid:
                try:
                    self._barrier.wait()
                except threading.BrokenBarrierError:
                    pass
                with self._lock:
                    self.charges += 1
                    self._paid = True
        return _serve(request)


@pytest.fixture
def ten_byte_segments(monkeypatch):
    monkeypatch.setattr(dr, "SEGMENT_THRESHOLD", 10)
    monkeypatch.setattr(dr, "SEGMENT_SIZE", 10)


@respx.mock
def test_a_segmented_download_is_charged_once(tmp_path, ten_byte_segments):
    """The first wave left together, so every segment that read the paid mark
    before segment 0 set it decremented the budget too: one download spent a
    `download_limit=3` share and the owner saw several downloads."""
    route = _PaidMarkRoute(wave=4)
    respx.get(URL).mock(side_effect=route)
    dest = tmp_path / "big.bin"

    dr.download_file_resumable(_api(), "fid", dest=dest, connections=4)

    assert dest.read_bytes() == DATA
    assert route.charges == 1


@respx.mock
def test_a_resumed_segmented_download_is_charged_once(tmp_path, ten_byte_segments):
    """After the resume-credit window the server charges a resume like a new
    download - once, if its siblings wait for the first one's answer."""
    route = _PaidMarkRoute(wave=4)
    respx.get(URL).mock(side_effect=route)
    dest = tmp_path / "big.bin"
    ck.part_path(dest).write_bytes(DATA[:10])
    ck.write(dest, ck.Checkpoint(file_id="fid", total=50, etag=ETAG, mode="segmented", segment_size=10, completed=[0]))

    dr.download_file_resumable(_api(), "fid", dest=dest, connections=4)

    assert dest.read_bytes() == DATA
    assert route.charges == 1


# --------------------------------------------------------------------------
# C1-04: nothing is written ahead of the data
# --------------------------------------------------------------------------


@respx.mock
def test_no_byte_is_written_ahead_of_the_data(tmp_path, ten_byte_segments):
    """Writing byte total-1 of a fresh file makes NTFS zero-fill everything
    below it first (one valid-data-length per stream), so a 30 GB download sat
    at "Starting..." while the disk wrote 30 GB of zeros. On Linux the same
    write leaves a hole, so what is observable here is the write itself: the
    .part must still be empty when the first segment is asked for."""
    dest = tmp_path / "big.bin"
    sizes: list[int] = []

    def _record(request: httpx.Request) -> httpx.Response:
        if request.headers.get("range") != "bytes=1-1":
            sizes.append(ck.part_path(dest).stat().st_size)
        return _serve(request)

    respx.get(URL).mock(side_effect=_record)
    dr.download_file_resumable(_api(), "fid", dest=dest, connections=4)

    assert dest.read_bytes() == DATA
    assert sizes[0] == 0


@respx.mock
def test_a_part_file_shorter_than_the_download_resumes(tmp_path, ten_byte_segments):
    """Grown by its writers, a paused .part ends at the furthest byte written,
    not at the file's size; a resume that demanded the full size started over."""
    route = respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "big.bin"
    ck.part_path(dest).write_bytes(DATA[:20])
    ck.write(
        dest, ck.Checkpoint(file_id="fid", total=50, etag=ETAG, mode="segmented", segment_size=10, completed=[0, 1])
    )

    dr.download_file_resumable(_api(), "fid", dest=dest, connections=4)

    assert dest.read_bytes() == DATA
    ranges = {c.request.headers.get("range") for c in route.calls}
    assert not {"bytes=0-9", "bytes=10-19"} & ranges, ranges


@respx.mock
def test_a_part_file_that_lost_a_completed_segment_starts_over(tmp_path, ten_byte_segments):
    route = respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "big.bin"
    ck.part_path(dest).write_bytes(DATA[:20])
    ck.write(
        dest, ck.Checkpoint(file_id="fid", total=50, etag=ETAG, mode="segmented", segment_size=10, completed=[0, 4])
    )

    dr.download_file_resumable(_api(), "fid", dest=dest, connections=4)

    assert dest.read_bytes() == DATA
    assert "bytes=40-49" in {c.request.headers.get("range") for c in route.calls}


# --------------------------------------------------------------------------
# C1-03: a tus upload outlasts a short outage and a Retry continues it
# --------------------------------------------------------------------------

TUS_URL = f"{SERVER}/uploads/"
UPLOAD_URL = f"{SERVER}/uploads/new-id"


class _Tusd:
    """tusd behind nginx: keeps what each PATCH delivered and answers HEAD
    with it. `outage` requests in a row fail at the transport layer, as they
    do while a laptop roams between access points. With `refuse_finish` the
    pre-finish hook refuses the upload: tusd keeps the last chunk and answers
    500."""

    def __init__(self, location: str = "/uploads/new-id") -> None:
        self.location = location
        self.offset = 0
        self.length = 0
        self.outage = 0
        self.refuse_finish = False
        self.patches: list[int] = []
        self.heads = 0
        self.router: respx.MockRouter | None = None

    def _down(self) -> bool:
        if self.outage > 0:
            self.outage -= 1
            return True
        return False

    def create(self, request: httpx.Request) -> httpx.Response:
        self.offset, self.length = 0, int(request.headers["Upload-Length"])
        return httpx.Response(201, headers={"Location": self.location})

    def patch(self, request: httpx.Request) -> httpx.Response:
        if self._down():
            raise httpx.ConnectError("network is unreachable")
        sent_at = int(request.headers["Upload-Offset"])
        self.patches.append(sent_at)
        if sent_at != self.offset:
            return httpx.Response(409)
        self.offset += len(request.content)
        if self.refuse_finish and self.offset == self.length:
            return httpx.Response(500, text="ERR_INTERNAL_SERVER_ERROR: unexpected response code from hook endpoint")
        return httpx.Response(204, headers={"Upload-Offset": str(self.offset)})

    def head(self, request: httpx.Request) -> httpx.Response:
        self.heads += 1
        if self._down():
            raise httpx.ConnectError("network is unreachable")
        return httpx.Response(200, headers={"Upload-Offset": str(self.offset)})


def _upload(f: pathlib.Path) -> dict:
    """`start_upload` as the views call it, minus Tk: run_with_progress never
    touches its root, so the worker runs on its thread and its callbacks wait
    in the async queue until drained here."""
    from fileheron_client.ui import _async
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
    )
    thread.join(timeout=30)
    while not _async._result_q.empty():
        callback, args = _async._result_q.get_nowait()
        callback(*args)
    return out


@pytest.fixture
def tusd():
    server = _Tusd()
    with respx.mock(assert_all_called=False) as router:
        router.post(TUS_URL).mock(side_effect=server.create)
        router.patch(UPLOAD_URL).mock(side_effect=server.patch)
        router.head(UPLOAD_URL).mock(side_effect=server.head)
        server.router = router
        yield server


def test_a_tus_upload_waits_out_a_short_outage(tmp_path, monkeypatch, tusd):
    """Three attempts 1 s and 4 s apart: a roaming laptop or nginx's 502 while
    an update recreates tusd failed a 29 GB upload after ~5 s."""
    from fileheron_client import tus

    naps: list[float] = []
    monkeypatch.setattr(tus.time, "sleep", naps.append)
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * 5000)
    tusd.outage = 6

    tus.upload_tus(server_url=SERVER, tus_endpoint="/uploads/", upload_metadata_header="k v", file_path=f)

    assert tusd.offset == 5000
    assert sum(naps) >= 30, f"gave up waiting after {sum(naps)} s"
    assert tusd.heads == len(naps), "every retry asks the server where the upload stands first"


def test_a_failed_upload_is_continued_not_sent_again(tmp_path, monkeypatch, tusd):
    """The upload URL lived only inside one attempt, so adding the file again
    created a new file row and sent every byte again."""
    from fileheron_client import tus
    from fileheron_client.ui import upload_worker as uw

    monkeypatch.setattr(tus.time, "sleep", lambda _s: None)
    monkeypatch.setattr(uw, "_direct_limit_bytes", 1)
    init = tusd.router.post(f"{SERVER}/api/uploads/init").mock(
        return_value=httpx.Response(
            200,
            json={
                "file_id": "fid-9",
                "tus_endpoint": "/uploads/",
                "upload_metadata_header": "fh_payload p,fh_sig s",
                "expires_at": "2026-12-06T12:00:00",
            },
        )
    )
    chunk = tus.DEFAULT_CHUNK
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * (2 * chunk + 1000))
    real_patch = tusd.patch

    def _link_dies_after_one_chunk(request: httpx.Request) -> httpx.Response:
        if tusd.offset >= chunk:
            tusd.outage = 10**6
        return real_patch(request)

    tusd.router.patch(UPLOAD_URL).mock(side_effect=_link_dies_after_one_chunk)
    assert "failed" in _upload(f)

    tusd.outage = 0
    tusd.router.patch(UPLOAD_URL).mock(side_effect=real_patch)
    retried = _upload(f)

    assert retried == {"done": "fid-9"}
    assert init.call_count == 1, "the Retry created the file again"
    assert tusd.offset == 2 * chunk + 1000
    assert tusd.patches.count(0) == 1, "byte 0 was sent twice"


def test_a_file_changed_since_the_failure_is_uploaded_afresh(tmp_path, monkeypatch, tusd):
    from fileheron_client import tus
    from fileheron_client.ui import upload_worker as uw

    monkeypatch.setattr(tus.time, "sleep", lambda _s: None)
    monkeypatch.setattr(uw, "_direct_limit_bytes", 1)
    init = tusd.router.post(f"{SERVER}/api/uploads/init").mock(
        return_value=httpx.Response(
            200,
            json={
                "file_id": "fid-9",
                "tus_endpoint": "/uploads/",
                "upload_metadata_header": "fh_payload p,fh_sig s",
                "expires_at": "2026-12-06T12:00:00",
            },
        )
    )
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * 10_000)
    tusd.outage = 10**6
    assert "failed" in _upload(f)

    tusd.outage = 0
    f.write_bytes(b"Y" * 12_000)
    assert _upload(f) == {"done": "fid-9"}

    assert init.call_count == 2
    assert tusd.offset == 12_000


def _init(file_id: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "file_id": file_id,
            "tus_endpoint": "/uploads/",
            "upload_metadata_header": "fh_payload p,fh_sig s",
            "expires_at": "2026-12-06T12:00:00",
        },
    )


def test_a_refused_last_chunk_is_not_done_and_a_retry_starts_afresh(tmp_path, monkeypatch, tusd):
    """tusd stores the last chunk, then answers 500 when the pre-finish hook
    refuses the upload (the share ended, the row was reaped, the hook or the
    database was down). Retried like a gateway error, the HEAD found every
    byte there and the row showed Done - and went into files-added - for a
    file the server never finished; a Retry continued it with nothing left to
    send and said Done again."""
    from fileheron_client import tus
    from fileheron_client.ui import upload_worker as uw

    monkeypatch.setattr(tus.time, "sleep", lambda _s: None)
    monkeypatch.setattr(uw, "_direct_limit_bytes", 1)
    init = tusd.router.post(f"{SERVER}/api/uploads/init").mock(side_effect=[_init("fid-1"), _init("fid-2")])
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * 10_000)
    tusd.refuse_finish = True
    assert "failed" in _upload(f)

    tusd.refuse_finish = False
    assert _upload(f) == {"done": "fid-2"}
    assert init.call_count == 2
    assert tusd.offset == 10_000
    assert tusd.patches.count(0) == 2, "the Retry did not send the file again"


def test_a_retry_the_server_no_longer_has_starts_a_new_upload(tmp_path, monkeypatch, tusd):
    """tusd forgets an upload that expired or that the stale-upload sweeper
    reaped, and the resume HEAD then answers 404: the Retry must start a new
    upload rather than keep failing on a URL the server no longer has."""
    from fileheron_client import tus
    from fileheron_client.ui import upload_worker as uw

    monkeypatch.setattr(tus.time, "sleep", lambda _s: None)
    monkeypatch.setattr(uw, "_direct_limit_bytes", 1)
    init = tusd.router.post(f"{SERVER}/api/uploads/init").mock(side_effect=[_init("fid-1"), _init("fid-2")])
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * 10_000)
    tusd.outage = 10**6
    assert "failed" in _upload(f)

    fresh = _Tusd("/uploads/fresh-id")
    tusd.router.head(UPLOAD_URL).mock(return_value=httpx.Response(404))
    tusd.router.post(TUS_URL).mock(side_effect=fresh.create)
    tusd.router.patch(f"{SERVER}/uploads/fresh-id").mock(side_effect=fresh.patch)
    assert _upload(f) == {"done": "fid-2"}

    assert init.call_count == 2
    assert fresh.offset == 10_000 and fresh.patches == [0]


# --------------------------------------------------------------------------
# C2-04: the new-share flow sends the batch-complete signal
# --------------------------------------------------------------------------


def _share_json(share_id: str = "s1") -> dict:
    return {
        "id": share_id,
        "kind": "outbound",
        "state": "active",
        "subject": "q4",
        "effective_subject": "q4",
        "message": None,
        "created_at": "2026-12-06T10:00:00",
        "expires_at": "2026-12-13T10:00:00",
        "created_by_id": 1,
        "recipient_user_ids": [2],
        "recipient_groups": [],
        "files": [],
    }


@respx.mock
def test_files_added_goes_in_chunks_the_server_accepts():
    """FilesAddedRequest takes at most 1,000 ids: a dropped folder of 1,001
    files got a 422 for the whole batch. Only the last chunk notifies, or the
    recipients hear once per chunk (the SPA's settled registrar)."""
    import json

    from fileheron_client.api import shares as shares_api

    sent: list[tuple[int, bool]] = []

    def _record(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append((len(body["file_ids"]), body["notify"]))
        return httpx.Response(200, json=_share_json())

    respx.post(f"{SERVER}/api/shares/s1/files-added").mock(side_effect=_record)
    out = shares_api.register_files_added(_api(), "s1", notify=True, file_ids=[f"f{i}" for i in range(1001)])

    assert sent == [(1000, False), (1, True)]
    assert out.id == "s1"


def test_the_new_share_flow_registers_its_files_once_they_settle():
    """AddFilesDialog and the web app send files-added; the new-share flow did
    not, so `upload_batch_done` stayed False and every desktop share waited for
    the 90-second quiet sweep - which announced a share whose slow file had
    not landed yet, and never announced that file."""
    done = _method_source("ui/upload_progress_view.py", "UploadProgressView", "_on_one_done")
    assert "self._file_ids[path] = file_id" in done
    settle = _method_source("ui/upload_progress_view.py", "UploadProgressView", "_check_all_complete")
    assert "self._register_settled()" in settle
    register = _method_source("ui/upload_progress_view.py", "UploadProgressView", "_register_settled")
    assert "api_pkg.register_files_added(" in register
    assert "notify=self._notify_recipients" in register
    assert "run_in_background(" in register
    panel = _code("ui/upload_panel.py")
    assert 'notify_recipients=getattr(me, "share_notify_recipients_default", True)' in panel or (
        "notify_recipients=self._notify_default" in panel and "share_notify_recipients_default" in panel
    )


def test_a_failed_upload_in_the_new_share_flow_can_be_retried():
    failed = _method_source("ui/upload_progress_view.py", "UploadProgressView", "_on_one_failed")
    assert 'row["retry"].grid(' in failed
    retry = _method_source("ui/upload_progress_view.py", "UploadProgressView", "_retry")
    assert "self._start_one(Path(path))" in retry
    assert "self._completed -= 1" in retry and "self._failed_count -= 1" in retry
    assert "start_upload(" in _method_source("ui/upload_progress_view.py", "UploadProgressView", "_start_one")


def test_the_chunk_size_is_the_servers_limit():
    """Read from both sides, so the two copies cannot drift apart."""
    from fileheron_client.api import shares as shares_api

    schema = SRC.parents[2] / "backend" / "app" / "schemas" / "share.py"
    if not schema.is_file():
        pytest.skip("backend/ is not in this checkout")
    tree = ast.parse(schema.read_text(encoding="utf-8"))
    request = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "FilesAddedRequest")
    field = next(n for n in request.body if isinstance(n, ast.AnnAssign) and n.target.id == "file_ids")
    limit = next(k.value.value for k in field.value.keywords if k.arg == "max_length")
    assert limit == shares_api.FILES_ADDED_MAX


# --------------------------------------------------------------------------
# C2-02: Edit expiry starts from the expiry the share has
# --------------------------------------------------------------------------


@pytest.fixture
def vienna():
    from fileheron_client.formatters import set_display_timezone

    set_display_timezone("Europe/Vienna")
    yield
    set_display_timezone(None)


@pytest.mark.parametrize(
    "stored,shown",
    [
        ((2026, 12, 13, 11, 0), (2026, 12, 13, 12, 0)),  # CET
        ((2026, 7, 13, 10, 0), (2026, 7, 13, 12, 0)),  # CEST
        ((2026, 12, 13, 23, 30), (2026, 12, 14, 0, 30)),  # the next day in Vienna
    ],
)
def test_ok_on_an_unchanged_expiry_keeps_the_instant(vienna, stored, shown):
    """The dialog put the stored naive-UTC digits into fields labelled with the
    instance zone, and OK read them back in that zone: an untouched OK moved
    the expiry by the zone's offset, and near midnight to another day."""
    from datetime import datetime

    from fileheron_client.api.shares import _expiry_to_utc_iso
    from fileheron_client.formatters import expiry_from_fields, expiry_prefill

    at = expiry_prefill(datetime(*stored))
    assert (at.year, at.month, at.day, at.hour, at.minute) == shown

    sent = _expiry_to_utc_iso(expiry_from_fields(at.date(), at.hour, at.minute))
    assert sent == datetime(*stored).isoformat() + "+00:00"


def test_the_expiry_dialog_fills_and_reads_its_fields_through_the_helpers():
    code = _code("ui/expiry_dialog.py")
    assert "default = expiry_prefill(current)" in code
    assert "chosen = expiry_from_fields(d, hh, mm)" in code


# --------------------------------------------------------------------------
# C2-03: one sign-in at a time, one main window
# --------------------------------------------------------------------------


def _first_statement(rel: str, cls: str, name: str) -> ast.stmt:
    import textwrap

    fn = ast.parse(textwrap.dedent(_method_source(rel, cls, name))).body[0]
    body = fn.body
    if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]  # the docstring
    return body[0]


def test_a_second_submit_while_signing_in_is_ignored():
    """Every entry binds <Return> to _on_signin and only the button was
    disabled, so a second Enter during the spinner - or one during the startup
    auto-login - started another sign-in: a second session, and with 2FA a
    replayed code that counted towards the lockout."""
    first = _first_statement("ui/login_window.py", "LoginOverlay", "_on_signin")
    assert ast.unparse(first) == "if self._busy:\n    return"
    assert "self._busy = busy" in _method_source("ui/login_window.py", "LoginOverlay", "_set_busy")
    init = _method_source("ui/login_window.py", "LoginOverlay", "__init__")
    assert init.index("self._busy = False") < init.index("self._build()")


def test_a_late_second_sign_in_never_builds_a_second_main_window():
    """The controller built a MainWindow per success without looking: the
    first one, with its live session, was orphaned under the second."""
    first = _first_statement("ui/controller.py", "AppController", "_on_signed_in")
    assert ast.unparse(first.test) == "self._main is not None"
    assert [ast.unparse(s) for s in first.body][-2:] == ["api.close()", "return"]


# --------------------------------------------------------------------------
# C2-05: Escape acts on the view that is showing, once
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel,cls,back",
    [
        ("ui/share_detail_view.py", "ShareDetailView", "self._on_back()"),
        ("ui/secret_detail_view.py", "SecretDetailView", "self._leave()"),
    ],
)
def test_a_detail_view_in_a_hidden_tab_ignores_escape(rel, cls, back):
    """Both detail views bind <Escape> on the root, whose tag every widget in
    the window carries, and CTkTabview only hides an inactive tab: Escape
    anywhere ran every open view's handler, and a hidden secret view cleared
    the text its one view had revealed and went back."""
    init = _method_source(rel, cls, "__init__")
    assert '.bind("<Escape>", lambda _e: self._on_escape(), add="+")' in init
    guard = _first_statement(rel, cls, "_on_escape")
    assert ast.unparse(guard.test) == "self.winfo_viewable()"
    assert [ast.unparse(s) for s in guard.body] == [back]


@pytest.mark.parametrize("rel", ["ui/settings_dialog.py", "ui/recipient_picker.py"])
def test_an_escape_handled_in_the_window_stops_there(rel):
    """Settings and the recipient search sit in the root window too; without
    "break" the root's own Escape bindings ran after theirs."""
    tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
    methods = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
    binds = [
        c
        for c in ast.walk(tree)
        if isinstance(c, ast.Call)
        and isinstance(c.func, ast.Attribute)
        and c.func.attr == "bind"
        and c.args
        and isinstance(c.args[0], ast.Constant)
        and c.args[0].value == "<Escape>"
    ]
    assert binds, "the Escape binding is gone"
    for call in binds:
        handler = call.args[1]
        if isinstance(handler, ast.Lambda):
            results = [handler.body]
        else:
            results = [n.value for n in ast.walk(methods[handler.attr]) if isinstance(n, ast.Return)]
        assert any(isinstance(r, ast.Constant) and r.value == "break" for r in results), ast.unparse(call)


# --------------------------------------------------------------------------
# C2-06: a running download is never started twice, and is shown running
# --------------------------------------------------------------------------


def _nested(rel: str, cls: str, method: str, name: str) -> str:
    import textwrap

    fn = ast.parse(textwrap.dedent(_method_source(rel, cls, method))).body[0]
    inner = next(n for n in ast.walk(fn) if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.unparse(inner)


def test_a_running_download_is_not_started_a_second_time():
    """Save all, or Download on a reopened page, started a second worker that
    'resumed' the first one's .part while the first kept writing, and took the
    first one's place in _IN_FLIGHT - out of reach of Pause, Cancel and the
    sign-out's pause_all_in_flight."""
    first = _first_statement("ui/share_detail_view.py", "ShareDetailView", "_spawn_download")
    assert isinstance(first, ast.With) and ast.unparse(first.items[0].context_expr) == "_IN_FLIGHT_LOCK"
    guard = first.body[0]
    assert ast.unparse(guard) == "if file_id in _IN_FLIGHT:\n    return"


def test_a_reopened_share_page_takes_over_a_running_download():
    """effective_status() is None for an ACTIVE row with a live worker, so the
    reopened page offered a plain Download for a file still downloading."""
    body = _method_source("ui/share_detail_view.py", "ShareDetailView", "_init_row_actions")
    adopt = body.index("running.view = self")
    assert adopt < body.index("self._show_running(file_id, running)") < body.index("dlreg.get(file_id)")
    show = _method_source("ui/share_detail_view.py", "ShareDetailView", "_show_running")
    assert "self._set_actions_active(file_id)" in show
    assert "row.update(dest=running.dest, cancel=running.cancel, pause=running.pause" in show


def test_a_resumed_download_keeps_its_progress_until_the_first_tick():
    """running.last started at (0, 0) on a resume too, and a failure or a pause
    before the first tick takes bytes_done from it: Resume a download paused
    at 90% while the server is unreachable and the row said 'Interrupted 0%' -
    and so did the registry, after a restart too."""
    import textwrap

    spawn = ast.parse(
        textwrap.dedent(_method_source("ui/share_detail_view.py", "ShareDetailView", "_spawn_download"))
    ).body[0]
    call = next(n for n in ast.walk(spawn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "_Running")
    last = next(k.value for k in call.keywords if k.arg == "last")
    assert ast.unparse(last) == "row['last'] if resume and row is not None else (0, 0)"
    body = ast.unparse(spawn)
    assert body.index("row = self._file_rows.get(file_id)") < body.index("_Running(")


def test_progress_and_outcome_reach_the_page_on_screen():
    for name in ("_on_progress", "_done", "_failed"):
        inner = _nested("ui/share_detail_view.py", "ShareDetailView", "_spawn_download", name)
        assert "_row_now()" in inner, name
        assert "row = self._file_rows" not in inner and "alive(self)" not in inner, name


def test_the_outcome_is_told_even_when_the_page_is_gone():
    """The old worker's _done/_failed returned on `not alive(self)` before
    their toast, so a download that ended after Back said nothing."""
    import textwrap

    spawn = ast.parse(textwrap.dedent(_method_source("ui/share_detail_view.py", "ShareDetailView", "_spawn_download")))
    for name, text in (("_done", "downloaded_body"), ("_failed", "download_failed_title")):
        fn = next(n for n in ast.walk(spawn) if isinstance(n, ast.FunctionDef) and n.name == name)
        at = next(
            i
            for i, stmt in enumerate(fn.body)
            if isinstance(stmt, ast.Expr) and ast.unparse(stmt).startswith("view._toast(") and text in ast.unparse(stmt)
        )
        for stmt in fn.body[:at]:
            bails = isinstance(stmt, ast.If) and any(isinstance(n, ast.Return) for n in ast.walk(stmt))
            assert not (bails and "alive(" in ast.unparse(stmt.test)), (
                f"{name} returns before its toast once the page is gone"
            )


# --------------------------------------------------------------------------
# C1-09: a name cannot reorder itself into another extension
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Rechnung_2026‮fdp.exe", "Rechnung_2026fdp.exe"),
        ("report⁧fdp⁩.exe", "reportfdp.exe"),
        ("a‎‏؜b.pdf", "ab.pdf"),
        ("‪‫‬‭name.doc", "name.doc"),
        ("⁦⁨x⁩.txt", "x.txt"),
    ],
)
def test_bidi_controls_never_reach_a_saved_name(raw, expected):
    """U+202E shows 'Rechnung_2026<RLO>fdp.exe' as 'Rechnung_2026exe.pdf' in
    Explorer: an executable that looks like a PDF, one double-click from
    running. Browsers strip these from download names for that reason."""
    from fileheron_client.safe_path import safe_download_leaf

    assert safe_download_leaf(raw) == expected


def test_the_client_strips_the_servers_bidi_set():
    """Two copies of one set: the server strips these from stored names and
    folders (utils/paths.BIDI_CONTROLS), the client from the names it saves
    and shows. Read from both sides, so they cannot drift apart."""
    from fileheron_client import safe_path

    paths = SRC.parents[2] / "backend" / "app" / "utils" / "paths.py"
    if not paths.is_file():
        pytest.skip("backend/ is not in this checkout")
    tree = ast.parse(paths.read_text(encoding="utf-8"))
    value = next(
        n.value
        for n in tree.body
        if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "BIDI_CONTROLS" for t in n.targets)
    )
    assert isinstance(value, ast.Call) and ast.unparse(value.func) == "frozenset", ast.unparse(value)
    assert frozenset(ast.literal_eval(value.args[0])) == safe_path._BIDI_CONTROLS


def test_joiners_reorder_nothing_and_stay():
    from fileheron_client.safe_path import safe_download_leaf

    family = "\U0001f468‍\U0001f469‍\U0001f467.png"
    persian = "می‌خواهم.txt"
    assert safe_download_leaf(family) == family
    assert safe_download_leaf(persian) == persian


def test_the_file_list_shows_the_name_without_them():
    render = _method_source("ui/share_detail_view.py", "ShareDetailView", "_render_files")
    assert "name = strip_bidi_controls(f.original_filename)" in render
    assert "f.original_filename, anchor=" not in render
    assert '"filename": name,' in render


# --------------------------------------------------------------------------
# C1-14: diagnostic logging keeps presigned URLs out of app.log
# --------------------------------------------------------------------------


@respx.mock
def test_app_log_never_holds_a_presigned_download_url(tmp_path):
    """httpx logs every request it sends, redirect hops included, at INFO with
    the full URL. A download from an S3-backed instance follows a 307 to a
    presigned object URL that fetches the file without signing in for 15
    minutes - and app.log is the file support asks a user to mail."""
    import logging

    from fileheron_client._trace import enable_diagnostic_logging

    log = tmp_path / "app.log"
    root = logging.getLogger()
    httpx_logger = logging.getLogger("httpx")
    saved = (root.level, httpx_logger.level, list(root.handlers))
    signed = "https://bucket.s3.example.com/obj?X-Amz-Expires=900&X-Amz-Signature=deadbeef"
    respx.get(URL).mock(return_value=httpx.Response(307, headers={"Location": signed}))
    respx.get(signed).mock(return_value=httpx.Response(200, content=b"bytes"))
    try:
        enable_diagnostic_logging(log)
        with httpx.Client() as client:
            assert client.get(URL, follow_redirects=True).content == b"bytes"
        logging.getLogger("fileheron_client.test").info("diagnostics reach app.log")
        for handler in root.handlers:
            handler.flush()
        text = log.read_text(encoding="utf-8")
    finally:
        for handler in [h for h in root.handlers if h not in saved[2]]:
            root.removeHandler(handler)
            handler.close()
        root.setLevel(saved[0])
        httpx_logger.setLevel(saved[1])

    assert "diagnostics reach app.log" in text
    assert "X-Amz-Signature" not in text


def test_the_app_starts_diagnostics_through_the_helper():
    main = _code("__main__.py")
    assert 'enable_diagnostic_logging(log_dir / "app.log")' in main
    assert "logging.FileHandler(" not in main


# --------------------------------------------------------------------------
# C2-07: a stored API token only ever goes to its own server
# --------------------------------------------------------------------------


def test_the_token_field_offers_only_the_typed_servers_token(tmp_keyring):
    from fileheron_client.config import set_secret, stored_api_token

    set_secret("api_token", "https://a.example.com", "fh_aaaaaaaa_tokenA")
    assert stored_api_token("https://a.example.com/") == "fh_aaaaaaaa_tokenA"
    assert stored_api_token(" a.example.com ") == "fh_aaaaaaaa_tokenA", "normalised the way sign-in stores it"
    assert stored_api_token("https://b.example.org") == ""
    assert stored_api_token("http://a.example.com") == "", "not a URL sign-in would use"
    assert stored_api_token("") == ""


def test_editing_the_server_url_replaces_the_prefilled_token():
    """The masked field was filled once, from the keyring entry of the URL
    present when the overlay opened, and Sign in sent it to whatever URL the
    field held by then - another organisation's instance, or a phishing one."""
    init = _method_source("ui/login_window.py", "LoginOverlay", "__init__")
    assert 'self.server_url_var.trace_add("write", self._on_server_url_edited)' in init
    edited = _first_statement("ui/login_window.py", "LoginOverlay", "_on_server_url_edited")
    assert ast.unparse(edited) == "self.api_token_var.set(stored_api_token(self.server_url_var.get()))"
    mode = _method_source("ui/login_window.py", "LoginOverlay", "_show_mode")
    assert "stored_api_token(self.server_url_var.get())" in mode
    assert "get_secret(" not in mode


# --------------------------------------------------------------------------
# C1-13: a CA certificate that is not a root is no trust anchor
# --------------------------------------------------------------------------
#
# On Windows the default context copies the CA (intermediate) store into
# OpenSSL beside ROOT, and Python 3.13+ sets VERIFY_X509_PARTIAL_CHAIN, so any
# cached intermediate - one Windows has distrusted included - verified a server
# on its own. A chain has to end at a root, as browsers build it. Asserted on
# the context every connection is handed rather than through a handshake: that
# needs a test PKI, and a private key in the repository trips secret scanners.


def _handshake_context(http: httpx.Client) -> ssl.SSLContext:
    """The context httpx hands each TLS handshake of this client - what a
    connection would verify with, not what a helper returns."""
    return http._transport._pool._ssl_context


def _assert_a_chain_must_end_at_a_root(ctx: ssl.SSLContext) -> None:
    assert not ctx.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN, "an intermediate in the store is a trust anchor"
    # Only that flag goes; the rest of the verification stays as Python sets it.
    assert ctx.verify_flags & ssl.VERIFY_X509_STRICT
    assert ctx.verify_flags & ssl.VERIFY_X509_TRUSTED_FIRST
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True


def test_the_api_clients_connections_need_a_chain_to_a_root():
    with _api() as api:
        _assert_a_chain_must_end_at_a_root(_handshake_context(api._http))


def test_the_upload_paths_connections_need_a_chain_to_a_root(tmp_path, monkeypatch, tusd):
    """tus opens its own clients, one per upload step."""
    from fileheron_client import tus

    opened: list[httpx.Client] = []

    class _Recorded(httpx.Client):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            opened.append(self)

    monkeypatch.setattr(tus.httpx, "Client", _Recorded)
    f = tmp_path / "big.bin"
    f.write_bytes(b"X" * 5000)
    tus.upload_tus(server_url=SERVER, tus_endpoint="/uploads/", upload_metadata_header="k v", file_path=f)

    assert tusd.offset == 5000
    assert opened, "the upload opened no client"
    for http in opened:
        _assert_a_chain_must_end_at_a_root(_handshake_context(http))


# --------------------------------------------------------------------------
# F2-03: an approval refused for a passed expiry says who can mend it
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("locale", "says"),
    [
        ("en", r"^This share's expiry has passed\. Its sender must extend it before it can be approved\.$"),
        (
            "de",
            r"^Das Ablaufdatum dieser Freigabe ist verstrichen\. "
            r"Der Absender muss es verlängern, bevor sie genehmigt werden kann\.$",
        ),
    ],
)
def test_a_passed_expiry_tells_the_approver_the_sender_must_extend_it(locale, says):
    """The server answers 409 SHARE_EXPIRY_PASSED to the approval of a held
    share whose expiry passed meanwhile. The client showed "The expiry date
    must be in the future" - advice about a field the approver never filled."""
    import re

    from fileheron_client import i18n

    i18n.set_locale(locale)
    try:
        shown = ApiError(409, "SHARE_EXPIRY_PASSED", "server text").localized()
    finally:
        i18n.set_locale("en")
    assert re.search(says, shown), shown
