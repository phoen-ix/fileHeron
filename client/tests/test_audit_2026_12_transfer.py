"""Audit 2026-12, tier 2: the API and transfer core (C1-05 .. C1-10).

Each test drives the real client code against a respx-mocked server and asserts
what reaches the wire or the caller.
"""

from __future__ import annotations

import ast
import json
import types
from pathlib import Path

import httpx
import pytest
import respx

from fileheron_client import i18n
from fileheron_client import secret_rules as rules
from fileheron_client.api import ApiClient
from fileheron_client.api import auth as auth_api
from fileheron_client.api import client as client_mod
from fileheron_client.api import download_checkpoint as ck
from fileheron_client.api import download_resumable as dr
from fileheron_client.api import download_segmented as seg
from fileheron_client.api import uploads as uploads_api
from fileheron_client.api.client import ApiError, SessionExpiredError

SERVER = "https://files.example.com"
URL = f"{SERVER}/api/files/fid/download"
DATA = bytes((i % 251) for i in range(50))
ETAG = '"abc-50"'
REPO = Path(__file__).resolve().parents[2]


def _token_api() -> ApiClient:
    return ApiClient(SERVER, api_token="fh_xx_yy")


def _session_api() -> ApiClient:
    api = ApiClient(SERVER)
    api.access_token = "stale-token"
    return api


def _ranged(request: httpx.Request) -> httpx.Response:
    rng = request.headers.get("range")
    if not rng:
        return httpx.Response(200, content=DATA, headers={"Content-Length": str(len(DATA)), "ETag": ETAG})
    a_s, b_s = rng.split("=", 1)[1].split("-", 1)
    a, b = int(a_s), min(int(b_s) if b_s else len(DATA) - 1, len(DATA) - 1)
    return httpx.Response(
        206,
        content=DATA[a : b + 1],
        headers={"Content-Range": f"bytes {a}-{b}/{len(DATA)}", "ETag": ETAG},
    )


def _envelope(status: int, code: str) -> httpx.Response:
    return httpx.Response(status, json={"error": f"server text for {code}", "code": code})


def _partial(dest: Path, n: int = 10, total: int = len(DATA)) -> None:
    ck.part_path(dest).write_bytes(DATA[:n])
    ck.write(dest, ck.Checkpoint(file_id="fid", total=total, etag=ETAG, mode="single"))


@pytest.fixture
def no_sleep(monkeypatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(seg.time, "sleep", slept.append)
    return slept


# --- C1-05: a 0- or 1-byte file is fetched without the probe ------------------


@respx.mock
@pytest.mark.parametrize("payload", [b"", b"X"], ids=["0-byte", "1-byte"])
def test_a_file_the_probe_cannot_satisfy_is_fetched_without_it(tmp_path, payload):
    """A server before the fix charged the probe's 416 as a download, so the GET
    after it paid again - or was refused on a download_limit=1 share."""
    ranges: list = []

    def _serve(request: httpx.Request) -> httpx.Response:
        ranges.append(request.headers.get("range"))
        return httpx.Response(200, content=payload, headers={"Content-Length": str(len(payload))})

    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "tiny.bin"
    dr.download_file_resumable(_token_api(), "fid", dest=dest, size_bytes=len(payload))

    assert ranges == [None], "one plain GET, no bytes=1-1 probe"
    assert dest.read_bytes() == payload


@respx.mock
def test_a_stale_partial_of_a_tiny_file_does_not_block_its_download(tmp_path):
    """Without the probe there is nothing to resume against; RESUME_PROBE_FAILED
    here would repeat on every try."""
    respx.get(URL).mock(return_value=httpx.Response(200, content=b"X", headers={"Content-Length": "1"}))
    dest = tmp_path / "tiny.bin"
    _partial(dest, n=1, total=1)

    dr.download_file_resumable(_token_api(), "fid", dest=dest, size_bytes=1)
    assert dest.read_bytes() == b"X"
    assert not ck.part_path(dest).exists() and not ck.ckpt_path(dest).exists()


@respx.mock
def test_a_416_probe_still_falls_back_to_one_plain_get(tmp_path):
    """When the caller does not know the size, the server's 416 to `bytes=1-1`
    means "too small to probe", not a refusal."""
    ranges: list = []

    def _serve(request: httpx.Request) -> httpx.Response:
        ranges.append(request.headers.get("range"))
        if request.headers.get("range"):
            return httpx.Response(416, headers={"Content-Range": "bytes */1"})
        return httpx.Response(200, content=b"X", headers={"Content-Length": "1"})

    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "tiny.bin"
    dr.download_file_resumable(_token_api(), "fid", dest=dest)
    assert ranges == ["bytes=1-1", None]
    assert dest.read_bytes() == b"X"


# --- C1-06: a resume the server refuses says why -----------------------------


@respx.mock
@pytest.mark.parametrize(
    ("status", "code"),
    [(410, "FILE_DELETED"), (410, "FILE_INFECTED"), (404, "FILE_NOT_FOUND"), (403, "FORBIDDEN")],
)
def test_a_refused_resume_raises_the_servers_reason(tmp_path, status, code):
    respx.get(URL).mock(return_value=_envelope(status, code))
    dest = tmp_path / "out.bin"
    _partial(dest)

    with pytest.raises(ApiError) as ei:
        dr.download_file_resumable(_token_api(), "fid", dest=dest, connections=1)
    assert (ei.value.status_code, ei.value.code) == (status, code)
    # Kept: the user decides (Discard), nothing is thrown away on their behalf.
    assert ck.owns_partial(dest, "fid")


@respx.mock
@pytest.mark.parametrize("status", [500, 503])
def test_a_resume_the_server_could_not_answer_is_still_resume_probe_failed(tmp_path, status):
    respx.get(URL).mock(return_value=_envelope(status, "INTERNAL_ERROR"))
    dest = tmp_path / "out.bin"
    _partial(dest)

    with pytest.raises(ApiError) as ei:
        dr.download_file_resumable(_token_api(), "fid", dest=dest, connections=1)
    assert ei.value.code == "RESUME_PROBE_FAILED"


# --- C1-07 + segment refusals: no retry for a verdict -------------------------


@respx.mock
def test_a_dead_session_ends_a_segment_on_its_first_attempt(tmp_path, no_sleep):
    """Retrying re-POSTed the same dead refresh cookie after 1 s and 4 s; an
    already-rotated one is a token reuse each time."""
    seg_route = respx.get(URL).mock(return_value=_envelope(401, "TOKEN_EXPIRED"))
    refresh = respx.post(f"{SERVER}/api/auth/refresh").mock(return_value=_envelope(401, "INVALID_REFRESH"))
    part = tmp_path / "out.bin.part"
    part.write_bytes(b"")

    with pytest.raises(SessionExpiredError):
        seg._fetch_segment(_session_api(), "/api/files/fid/download", {}, part, 0, 9, lambda _n: None)
    assert (seg_route.call_count, refresh.call_count, no_sleep) == (1, 1, [])


@respx.mock
def test_parallel_segments_post_a_dead_refresh_cookie_once(tmp_path, no_sleep):
    """All N workers 401 together; a refused refresh leaves the access token as
    it was, so the single-flight did not spare the others and each POSTed the
    dead cookie again."""
    respx.get(URL).mock(return_value=_envelope(401, "TOKEN_EXPIRED"))
    refresh = respx.post(f"{SERVER}/api/auth/refresh").mock(return_value=_envelope(401, "TOKEN_REUSE"))
    api = _session_api()
    part = tmp_path / "out.bin.part"
    part.write_bytes(b"")

    for i in range(4):
        with pytest.raises(SessionExpiredError):
            seg._fetch_segment(api, "/api/files/fid/download", {}, part, i * 10, i * 10 + 9, lambda _n: None)
    assert refresh.call_count == 1

    # Keyed on the token: a new sign-in on the same client is not refused.
    api.set_access_token("new-token", 900)
    with pytest.raises(SessionExpiredError):
        api.refresh_bearer("Bearer new-token")
    assert refresh.call_count == 2


@respx.mock
@pytest.mark.parametrize(
    ("status", "code"),
    [(410, "SHARE_DOWNLOAD_LIMIT_REACHED"), (410, "FILE_DELETED"), (404, "FILE_NOT_FOUND"), (403, "FORBIDDEN")],
)
def test_a_refused_segment_raises_the_servers_envelope_without_retrying(tmp_path, no_sleep, status, code):
    """It raised OSError("expected 206, got HTTP 410"), retried it twice and
    toasted that English text."""
    route = respx.get(URL).mock(return_value=_envelope(status, code))
    part = tmp_path / "out.bin.part"
    part.write_bytes(b"")

    with pytest.raises(ApiError) as ei:
        seg._fetch_segment(_token_api(), "/api/files/fid/download", {}, part, 0, 9, lambda _n: None)
    assert (ei.value.status_code, ei.value.code) == (status, code)
    assert (route.call_count, no_sleep) == (1, [])


@respx.mock
@pytest.mark.parametrize("status", [429, 503])
def test_a_segment_the_server_could_not_serve_yet_is_retried(tmp_path, no_sleep, status):
    route = respx.get(URL).mock(side_effect=[_envelope(status, "BUSY"), _ranged])
    part = tmp_path / "out.bin.part"
    part.write_bytes(b"")

    seg._fetch_segment(_token_api(), "/api/files/fid/download", {}, part, 0, 9, lambda _n: None)
    assert route.call_count == 2 and len(no_sleep) == 1
    assert part.read_bytes() == DATA[:10]


@respx.mock
def test_a_refused_first_segment_leaves_no_partial_behind(tmp_path, monkeypatch, no_sleep):
    """A spent share serves the free probe and refuses the first segment: an
    empty .part and its checkpoint stayed, offered for a Resume that failed the
    same way every time."""
    monkeypatch.setattr(dr, "SEGMENT_THRESHOLD", 10)
    monkeypatch.setattr(dr, "SEGMENT_SIZE", 10)

    def _serve(request: httpx.Request) -> httpx.Response:
        if request.headers.get("range") == "bytes=1-1":
            return _ranged(request)
        return _envelope(410, "SHARE_DOWNLOAD_LIMIT_REACHED")

    respx.get(URL).mock(side_effect=_serve)
    dest = tmp_path / "out.bin"

    with pytest.raises(ApiError) as ei:
        dr.download_file_resumable(_token_api(), "fid", dest=dest, connections=4)
    assert ei.value.code == "SHARE_DOWNLOAD_LIMIT_REACHED"
    assert not ck.part_path(dest).exists() and not ck.ckpt_path(dest).exists()


# --- C1-08: a direct upload refreshes ahead instead of sending twice ----------


def _login(api: ApiClient, lifetime: int = 900) -> None:
    respx.post(f"{SERVER}/api/auth/login").mock(
        return_value=httpx.Response(200, json={"access_token": "stale-token", "expires_in_seconds": lifetime})
    )
    auth_api.login(api, email="a@b.c", password="pw")


def _later(monkeypatch, seconds: float) -> None:
    now = client_mod.time.time()
    monkeypatch.setattr(client_mod, "time", types.SimpleNamespace(time=lambda: now + seconds))


def _upload_route(sizes: list[int]):
    def _serve(request: httpx.Request) -> httpx.Response:
        sizes.append(len(request.content))
        if request.headers.get("authorization") != "Bearer fresh-token":
            return _envelope(401, "TOKEN_EXPIRED")
        return httpx.Response(201, json={"file_id": "f1", "size_bytes": 5, "sha256_hex": None, "state": "uploading"})

    return respx.post(f"{SERVER}/api/uploads/direct").mock(side_effect=_serve)


@respx.mock
def test_a_direct_upload_with_little_token_left_refreshes_first_and_sends_once(tmp_path, monkeypatch):
    """The server checks the token only after the whole multipart body is in, so
    an expired one cost the file twice (the 401 replay)."""
    api = ApiClient(SERVER)
    _login(api)
    _later(monkeypatch, 600)  # 300 s of a 900 s token left
    refresh = respx.post(f"{SERVER}/api/auth/refresh").mock(
        return_value=httpx.Response(200, json={"access_token": "fresh-token", "expires_in_seconds": 900})
    )
    sizes: list[int] = []
    _upload_route(sizes)
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")

    uploads_api.upload_direct(api, share_id="s1", file_path=f)
    assert refresh.call_count == 1
    assert len(sizes) == 1, "the body went out twice"


@respx.mock
def test_a_fresh_token_is_not_refreshed_before_an_upload(tmp_path, monkeypatch):
    """Not once per file: a batch of small files would rotate the refresh
    cookie for every one."""
    api = ApiClient(SERVER)
    _login(api)
    _later(monkeypatch, 300)  # 600 s of 900 left
    refresh = respx.post(f"{SERVER}/api/auth/refresh").mock(
        return_value=httpx.Response(200, json={"access_token": "fresh-token", "expires_in_seconds": 900})
    )
    route = respx.post(f"{SERVER}/api/uploads/direct").mock(
        return_value=httpx.Response(201, json={"file_id": "f1", "size_bytes": 5, "sha256_hex": None, "state": "x"})
    )
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")

    uploads_api.upload_direct(api, share_id="s1", file_path=f)
    assert (refresh.call_count, route.call_count) == (0, 1)


@respx.mock
def test_a_dead_session_is_found_before_the_upload_starts(tmp_path, monkeypatch):
    api = ApiClient(SERVER)
    _login(api)
    _later(monkeypatch, 800)
    respx.post(f"{SERVER}/api/auth/refresh").mock(return_value=_envelope(401, "INVALID_REFRESH"))
    route = respx.post(f"{SERVER}/api/uploads/direct")
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")

    with pytest.raises(SessionExpiredError):
        uploads_api.upload_direct(api, share_id="s1", file_path=f)
    assert not route.called


@respx.mock
def test_a_refresh_the_server_did_not_answer_does_not_stop_the_upload(tmp_path, monkeypatch):
    """The token may still last; the 401 replay remains the fallback."""
    api = ApiClient(SERVER)
    _login(api)
    _later(monkeypatch, 800)
    respx.post(f"{SERVER}/api/auth/refresh").mock(return_value=httpx.Response(503, text="<html>bad gateway</html>"))
    route = respx.post(f"{SERVER}/api/uploads/direct").mock(
        return_value=httpx.Response(201, json={"file_id": "f1", "size_bytes": 5, "sha256_hex": None, "state": "x"})
    )
    f = tmp_path / "a.bin"
    f.write_bytes(b"hello")

    uploads_api.upload_direct(api, share_id="s1", file_path=f)
    assert route.call_count == 1
    assert route.calls[0].request.headers["authorization"] == "Bearer stale-token"


# --- C1-10: no raw bodies, a passphrase cap -----------------------------------


@pytest.fixture
def german():
    i18n.set_locale("de")
    yield
    i18n.set_locale("en")


def test_a_422_without_an_envelope_shows_localized_text_not_the_body(german):
    """FastAPI's 422 echoes what it refused - here a passphrase - and the form
    showed that JSON as the error."""
    resp = httpx.Response(
        422,
        json={"detail": [{"type": "string_too_long", "loc": ["body", "passphrase"], "input": "hunter2" * 40}]},
    )
    err = client_mod._envelope_from_response(resp)
    shown = err.localized()
    # Since v1.8.0 the field is named (which one, and why) - still without a
    # word of what was typed.
    assert err.code == client_mod.FIELD_ERRORS
    assert shown == "Bitte prüfen: Passphrase ist ungültig"
    assert "hunter2" not in shown and "detail" not in shown and "hunter2" not in repr(err)
    # A 422 naming no field keeps the generic sentence.
    bare = client_mod._envelope_from_response(httpx.Response(422, json={"detail": "hunter2"}))
    assert bare.code == "HTTP_ERROR"
    assert bare.localized() == i18n.t("errors.HTTP_ERROR", status=422) and "hunter2" not in bare.localized()


def test_a_proxy_page_reads_as_server_unavailable(german):
    resp = httpx.Response(502, text="<html><body>502 Bad Gateway</body></html>")
    err = client_mod._envelope_from_response(resp)
    assert (err.code, err.localized()) == ("SERVER_UNAVAILABLE", i18n.t("errors.SERVER_UNAVAILABLE"))


def test_an_envelope_still_carries_the_servers_code_and_text():
    resp = httpx.Response(410, json={"error": "File has been deleted.", "code": "FILE_DELETED", "request_id": "r1"})
    err = client_mod._envelope_from_response(resp)
    assert (err.code, err.message, err.request_id) == ("FILE_DELETED", "File has been deleted.", "r1")


@pytest.mark.parametrize(
    ("length", "blocked"),
    [(rules.MAX_PASSPHRASE, False), (rules.MAX_PASSPHRASE + 1, True)],
)
def test_a_passphrase_past_the_servers_cap_blocks_send(length, blocked):
    pp = "p" * length
    form = rules.SecretForm(content="x", has_picked=True, passphrase=pp, passphrase_repeat=pp)
    req = rules.RequestForm(label="x", has_picked=True, passphrase=pp, passphrase_repeat=pp)
    for found in (
        rules.secret_blockers(form, rules.DEFAULT_LIMITS),
        rules.request_blockers(req, rules.DEFAULT_LIMITS),
        rules.answer_blockers("x", pp, pp),
    ):
        keys = [k for k, _ in found]
        assert ("secrets.blockers.passphrase_long" in keys) is blocked, keys


def test_the_passphrase_bounds_are_the_servers():
    """Read from both sides: the three create schemas the forms post to."""
    schemas = {
        "secret.py": ("CreateSecretRequest",),
        "secret_request.py": ("CreateSecretRequestRequest", "AnswerSecretRequestRequest"),
    }
    seen = 0
    for module, classes in schemas.items():
        path = REPO / "backend" / "app" / "schemas" / module
        if not path.is_file():
            pytest.skip("backend/ is not in this checkout")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in classes:
                field = next(n for n in node.body if isinstance(n, ast.AnnAssign) and n.target.id == "passphrase")
                bounds = {k.arg: k.value.value for k in field.value.keywords if k.arg in ("min_length", "max_length")}
                assert bounds == {"min_length": rules.MIN_PASSPHRASE, "max_length": rules.MAX_PASSPHRASE}, node.name
                seen += 1
    assert seen == 3


def test_the_new_texts_exist_in_both_locales():
    for loc in ("en", "de"):
        table = json.loads((REPO / "client/src/fileheron_client/locales" / f"{loc}.json").read_text(encoding="utf-8"))
        assert "{n}" in table["secrets"]["blockers"]["passphrase_long"], loc
        assert "{status}" in table["errors"]["HTTP_ERROR"], loc
