"""Desktop-client findings from the 2026-07-30 audit.

client-3  the settings overlay ran `logout()` - a blocking HTTP round-trip -
          directly on the Tk main thread, freezing the window for its duration
          and for the full httpx timeout when the server was unreachable, which
          is one of the moments a user most wants to sign out.
client-4  direct uploads (anything up to 100 MB - the common case) reported
          progress exactly once, after the request returned. The row sat on
          "Pending" at 0% for the whole transfer and then jumped to done.
client-5  the downloads registry recorded total=0, because `upsert` runs before
          the first byte and nothing ever wrote the real size back - so a Resume
          offered after an app restart had no size to show a bar against.
client-6  a download whose initial range probe failed wrote a checkpoint with
          total=0. That can never match a later probe, so the partial was
          discarded and every byte already fetched was thrown away.
client-7  a download that failed before any bytes landed left an orphan
          .fhdownload sidecar next to the user's chosen destination, with no UI
          that ever mentions it again.
client-9  README and config.py both said the refresh token is stored in Windows
          Credential Manager. It never has been - only an API token is
          persisted; a password session lives in memory for the life of the
          process.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
import respx

SRC = Path(__file__).resolve().parents[1] / "src" / "fileheron_client"


# --- client-4 ----------------------------------------------------------------


def test_a_direct_upload_reports_progress_as_it_sends():
    from fileheron_client.api.uploads import _ProgressReader

    seen: list[tuple[int, int]] = []

    class _Raw:
        def __init__(self):
            self.data = b"x" * 10
            self.pos = 0

        def read(self, size=-1):
            chunk = self.data[self.pos : self.pos + (size if size > 0 else len(self.data))]
            self.pos += len(chunk)
            return chunk

        def seek(self, *a, **k):
            self.pos = 0
            return 0

        def tell(self):
            return self.pos

    reader = _ProgressReader(_Raw(), 10, lambda done, total: seen.append((done, total)))
    while reader.read(4):
        pass

    assert seen == [(4, 10), (8, 10), (10, 10)], seen


def test_a_retry_rewinds_the_counter_with_the_body():
    """httpx re-reads the body on a redirect or retry; without the rewind the
    bar would run past 100%."""
    from fileheron_client.api.uploads import _ProgressReader

    seen: list[int] = []

    class _Raw:
        def __init__(self):
            self.pos = 0

        def read(self, size=-1):
            if self.pos >= 8:
                return b""
            self.pos += 4
            return b"xxxx"

        def seek(self, *a, **k):
            self.pos = 0
            return 0

        def tell(self):
            return self.pos

    reader = _ProgressReader(_Raw(), 8, lambda done, _t: seen.append(done))
    reader.read(4)
    reader.seek(0)
    reader.read(4)
    assert seen == [4, 4], seen


def test_a_failing_progress_callback_cannot_break_the_upload():
    """The callback is a UI update; an exception there must not abort a
    transfer that is otherwise fine."""
    from fileheron_client.api.uploads import _ProgressReader

    class _Raw:
        def __init__(self):
            self.done = False

        def read(self, size=-1):
            if self.done:
                return b""
            self.done = True
            return b"abc"

        def tell(self):
            return 3

    def _boom(_d, _t):
        raise RuntimeError("widget destroyed")

    reader = _ProgressReader(_Raw(), 3, _boom)
    assert reader.read(3) == b"abc"


# --- client-3 ----------------------------------------------------------------


def _sign_out_source() -> str:
    """Source of `_on_sign_out`, read from the FILE.

    Not via `inspect.getsource` on an imported module: importing
    `fileheron_client.ui` pulls in CustomTkinter and therefore tkinter, which CI
    runners do not have - the reason every UI test here is structural (see
    conftest)."""
    src = (SRC / "ui" / "settings_dialog.py").read_text(encoding="utf-8")
    start = src.index("def _on_sign_out(")
    rest = src[start:]
    nxt = rest.find("\n    def ", 1)
    return rest if nxt == -1 else rest[:nxt]


def test_sign_out_does_not_block_the_tk_thread():
    src = _sign_out_source()
    assert "run_in_background" in src, "logout still runs on the Tk main thread"
    assert "api_pkg.logout(api)" in src


def test_the_local_credentials_are_cleared_regardless_of_the_server():
    """A laptop that has left the office must still be able to sign out."""
    src = _sign_out_source()
    # The API token is the only secret ever persisted (config.py); the dead
    # clear_secret("refresh") that used to sit beside it is gone.
    clear_at = src.index('clear_secret("api_token"')
    bg_at = src.index("run_in_background")
    assert bg_at < clear_at
    # ...and no `.join()` / result wait between them.
    assert ".join()" not in src


def test_no_other_blocking_api_call_remains_on_the_tk_thread():
    """Every HTTP call in this overlay must go through the background helper.

    Generic over `api_pkg.<anything>(...)`, not a list of two names: the first
    version knew only `logout` and `get_current_api_token`, so `patch_locale`
    - called inline from the language picker, freezing the window for a full
    round-trip - passed it for a year. A call counts as off-thread when it sits
    inside a lambda or a function nested in a method (the shape every
    `run_in_background` call site here has).
    """
    source = (SRC / "ui" / "settings_dialog.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def _scopes(node: ast.AST) -> list[ast.AST]:
        out = []
        cur = parents.get(node)
        while cur is not None:
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                out.append(cur)
            cur = parents.get(cur)
        return out

    seen: set[str] = set()
    on_thread: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "api_pkg"):
            continue
        seen.add(func.attr)
        scopes = _scopes(node)
        # A lambda, or a def nested inside another def (the method).
        nested = (
            any(isinstance(s, ast.Lambda) for s in scopes)
            or len([s for s in scopes if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]) >= 2
        )
        if not nested:
            on_thread.append((func.attr, node.lineno))
    assert {"logout", "get_current_api_token", "patch_locale"} <= seen, (
        f"the calls vanished; this guard would be vacuous (saw {sorted(seen)})"
    )
    assert not on_thread, f"HTTP calls still run on the Tk main thread: {on_thread}"


# --- client-5 ----------------------------------------------------------------


@pytest.fixture
def registry(tmp_path, monkeypatch):
    from fileheron_client import downloads_registry as dlreg

    monkeypatch.setattr(dlreg, "_registry_path", lambda: tmp_path / "downloads.json")
    return dlreg


def test_the_registry_learns_the_total_once_it_is_known(registry):
    registry.upsert("f1", dest="/tmp/a.bin", filename="a.bin", total=0)
    assert registry.get("f1")["total"] == 0

    registry.set_total("f1", 4096)
    assert registry.get("f1")["total"] == 4096


def test_a_zero_total_never_overwrites_a_real_one(registry):
    """The progress tick fires with total=0 when the server sent no length."""
    registry.upsert("f1", dest="/tmp/a.bin", filename="a.bin", total=4096)
    registry.set_total("f1", 0)
    assert registry.get("f1")["total"] == 4096


def test_setting_the_total_for_an_unknown_file_is_a_no_op(registry):
    registry.set_total("nope", 10)
    assert registry.get("nope") is None


def test_the_download_view_records_it():
    src = (SRC / "ui" / "share_detail_view.py").read_text(encoding="utf-8")
    assert "dlreg.set_total(file_id, total)" in src


# --- client-6 / client-7 -----------------------------------------------------


_SERVER = "https://files.example.com"
_URL = f"{_SERVER}/api/files/fid/download"
_DATA = bytes(i % 251 for i in range(50))
_ETAG = '"abc-50"'


def _probe_answer() -> "httpx.Response":
    return httpx.Response(206, content=_DATA[1:2], headers={"Content-Range": "bytes 1-1/50", "ETag": _ETAG})


@respx.mock
def test_the_checkpoint_records_the_size_the_download_itself_reported(tmp_path, monkeypatch):
    """Written before the request, `total` was whatever the probe produced -
    nothing when the server answers no ranges - and a checkpoint recording 0
    can never match a later resume. Here the probe learns nothing, the download
    is paused part-way, and the checkpoint it leaves is read. (This compared
    the positions of two calls in the source.)"""
    import threading

    from fileheron_client.api import download_checkpoint as ck
    from fileheron_client.api import download_resumable as dr
    from fileheron_client.api.client import ApiClient
    from fileheron_client.api.download_resumable import DownloadPaused

    monkeypatch.setattr(dr, "CHUNK", 10)
    respx.get(_URL).mock(
        side_effect=lambda _request: httpx.Response(200, content=_DATA, headers={"Content-Length": "50"})
    )
    dest = tmp_path / "out.bin"
    pause = threading.Event()

    with pytest.raises(DownloadPaused):
        dr.download_file_resumable(
            ApiClient(_SERVER, api_token="fh_xx_yy"),
            "fid",
            dest=dest,
            connections=1,
            on_progress=lambda done, _total: pause.set() if done >= 20 else None,
            pause=pause,
        )

    left = ck.read(dest)
    assert left is not None and left.total == 50, left
    assert 0 < ck.part_path(dest).stat().st_size < 50, "a pause keeps what it has"


class _Dies(httpx.SyncByteStream):
    """A response body that breaks after the given chunks."""

    def __init__(self, *chunks: bytes) -> None:
        self._chunks = chunks

    def __iter__(self):
        yield from self._chunks
        raise httpx.ReadError("connection reset by peer")


def _breaks_after(*chunks: bytes):
    def _serve(request: "httpx.Request") -> "httpx.Response":
        if request.headers.get("range") == "bytes=1-1":
            return _probe_answer()
        return httpx.Response(200, stream=_Dies(*chunks), headers={"Content-Length": "50", "ETag": _ETAG})

    return _serve


@respx.mock
def test_a_download_that_failed_before_its_first_byte_leaves_nothing_behind(tmp_path):
    """The response started, so the checkpoint was written, and then the
    connection broke: no file, and so no sidecar to sit beside nothing in the
    user's folder. (This looked for two strings below `_run_single`; they had
    moved into a helper and the test went on passing on text it no longer
    understood.)"""
    from fileheron_client.api import download_checkpoint as ck
    from fileheron_client.api import download_resumable as dr
    from fileheron_client.api.client import ApiClient

    respx.get(_URL).mock(side_effect=_breaks_after())
    dest = tmp_path / "out.bin"

    with pytest.raises(httpx.ReadError):
        dr.download_file_resumable(ApiClient(_SERVER, api_token="fh_xx_yy"), "fid", dest=dest, connections=1)

    assert list(tmp_path.iterdir()) == []
    assert ck.read(dest) is None


@respx.mock
def test_a_download_that_failed_part_way_keeps_what_it_has(tmp_path, monkeypatch):
    """Control: bytes that did land stay resumable."""
    from fileheron_client.api import download_checkpoint as ck
    from fileheron_client.api import download_resumable as dr
    from fileheron_client.api.client import ApiClient

    monkeypatch.setattr(dr, "CHUNK", 10)
    respx.get(_URL).mock(side_effect=_breaks_after(_DATA[:10], _DATA[10:20]))
    dest = tmp_path / "out.bin"

    with pytest.raises(httpx.ReadError):
        dr.download_file_resumable(ApiClient(_SERVER, api_token="fh_xx_yy"), "fid", dest=dest, connections=1)

    assert ck.part_path(dest).read_bytes() == _DATA[:20]
    assert ck.owns_partial(dest, "fid")


# --- client-9 ----------------------------------------------------------------


def test_only_an_api_token_is_ever_persisted():
    """The refresh token has never been written to the keyring; both docs said
    it was."""
    blob = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))
    assert 'set_secret("refresh"' not in blob
    assert 'set_secret("api_token"' in blob


@pytest.mark.parametrize("path", ["config.py", "../../README.md"])
def test_the_docs_do_not_claim_the_refresh_token_is_stored(path):
    target = (
        (SRC / path).resolve() if not path.startswith("..") else (Path(__file__).resolve().parents[1] / "README.md")
    )
    text = target.read_text(encoding="utf-8")
    lowered = text.lower()
    if "credential manager" in lowered or "keyring" in lowered:
        # Any mention must not attach the refresh token to it.
        for line_no, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            if "refresh" in low and ("keyring" in low or "credential manager" in low):
                assert "never" in low or "not" in low or "memory" in low, (
                    f"{target.name}:{line_no} still says the refresh token is stored"
                )


def test_the_client_test_count_in_the_readme_is_real():
    """It said "~15 unit tests" for a suite ten times that size, in the file a
    contributor reads to decide whether the suite is worth trusting - and later
    "399 tests" while the suite had 570 (promotion analysis F-039)."""
    import re
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    # What pytest itself counts, parametrized cases included: the number a
    # reader sees when they run the suite.
    listed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", "-o", "addopts="],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    counted = re.search(r"(\d+) tests? collected", listed.stdout)
    assert counted, listed.stdout[-400:]
    actual = int(counted.group(1))
    assert actual > 100
    # An exact number goes stale on the next test added, so the README gives a
    # round one ("~600") and this keeps it within 15%.
    claimed = re.search(r"pytest\s+#\s*~?(\d+)", readme) or re.search(r"(\d+)\s+tests", readme)
    assert claimed, "the README no longer states a test count at all"
    stated = int(claimed.group(1))
    assert abs(stated - actual) <= actual * 0.15, f"README claims {stated} tests; pytest collects {actual}"


def test_the_conftest_names_the_toolkit_the_client_actually_uses():
    """It named PySide6 - a framework this client has never shipped - in the
    file that explains WHY the UI tests are structural."""
    doc = (Path(__file__).resolve().parent / "conftest.py").read_text(encoding="utf-8")
    header = doc[: doc.index('"""', 3) + 3]
    assert "CustomTkinter" in header or "customtkinter" in header
    if "PySide6" in header:
        assert "never" in header, "PySide6 is still named as a live constraint"


def test_json_registry_stays_parseable(registry):
    """Belt and braces on the file the Resume index lives in."""
    registry.upsert("f1", dest="/tmp/a.bin", filename="a.bin", total=1)
    registry.set_total("f1", 2)
    raw = registry._registry_path().read_text(encoding="utf-8")
    assert json.loads(raw)["f1"]["total"] == 2
