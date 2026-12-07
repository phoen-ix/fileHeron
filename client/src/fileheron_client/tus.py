"""Tiny TUS 1.0.0 client.

Why hand-rolled instead of ``tuspy``: tuspy doesn't accommodate the
pre-built ``Upload-Metadata`` header coming from
``/api/uploads/init`` cleanly, the protocol is small, and we want
explicit control over chunk size + retry/resume.

Wire flow:
1. POST to the TUS endpoint URL with ``Upload-Length`` + the
   pre-signed ``Upload-Metadata`` header → server returns 201 with
   the new upload's URL in the ``Location`` header.
2. PATCH chunks (``Content-Type: application/offset+octet-stream``,
   ``Upload-Offset: <bytes-sent-so-far>``).
3. On any chunk failure: back off, HEAD the upload URL → read
   ``Upload-Offset`` → resume PATCH from there, for minutes.
4. A failed upload can be continued later (``resume_tus``): HEAD the
   upload URL and send from the offset the server reports.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from .api.client import _ssl_context

logger = logging.getLogger("fileheron_client.tus")

TUS_VERSION = "1.0.0"
DEFAULT_CHUNK = 4 * 1024 * 1024  # 4 MiB
# The waits between attempts at one chunk, four minutes in all: Wi-Fi roaming,
# a VPN reconnect, nginx answering 502 while an update recreates tusd. Three
# attempts 1 s and 4 s apart gave up after ~5 s.
BACKOFF_SECONDS = (1, 2, 4, 8, 15, 30, 30, 30, 30, 30, 30, 30)
MAX_RETRIES = len(BACKOFF_SECONDS) + 1  # total attempts per chunk


class TusError(RuntimeError):
    """Wraps the underlying HTTP error so the UI can render it.
    ``refused_at_end``: the server refused the PATCH carrying the last bytes
    (tusd answers 500 when its pre-finish hook refuses the upload after storing
    them). That upload is never finished, and continuing it can find nothing
    left to send and look done."""

    def __init__(self, message: str, *, status_code: Optional[int] = None, refused_at_end: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.refused_at_end = refused_at_end


def _absolute(server_url: str, location_or_path: str) -> str:
    if location_or_path.startswith(("http://", "https://")):
        return location_or_path
    return urljoin(server_url.rstrip("/") + "/", location_or_path.lstrip("/"))


def _same_origin(server_url: str, location: str) -> str:
    """Resolve a TUS ``Location`` but ALWAYS force it onto the scheme + host we
    connected to.

    tusd runs ``-behind-proxy`` and builds the created-upload Location from the
    forwarded headers. If the reverse proxy passes ``X-Forwarded-Proto: http``
    (e.g. nginx overriding it with ``$scheme`` on the internal hop), tusd hands
    back an ``http://`` Location even though the client is on https. PATCHing
    that triggers an http→https **308 redirect** that httpx won't follow - and
    following it would strip the ``Authorization`` header across the scheme
    change. The upload is always same-origin, so we keep only the path + query
    from the Location and graft on our own scheme + host."""
    su = urlsplit(server_url)
    loc = urlsplit(location)
    path = loc.path or "/"
    if not loc.scheme and not loc.netloc and not path.startswith("/"):
        path = "/" + path  # bare-relative Location, e.g. "uploads/abc"
    return urlunsplit((su.scheme, su.netloc, path, loc.query, ""))


def upload_tus(
    *,
    server_url: str,
    tus_endpoint: str,
    upload_metadata_header: str,
    file_path: Path,
    chunk_size: int = DEFAULT_CHUNK,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 120.0,
    on_created: Optional[Callable[[str], None]] = None,
) -> str:
    """Upload ``file_path`` via the TUS resumable protocol. Returns the
    final upload URL (for debugging / log correlation). ``on_created`` hears
    the upload URL as soon as the server has made it, so a failed upload can
    be continued with ``resume_tus``."""
    # Snapshot the size once and declare it as Upload-Length. If the user
    # edits the file mid-upload (finding C9 - TOCTOU), the streamed bytes
    # will diverge from this length and the server rejects the final chunk;
    # we don't try to recover (re-statting mid-stream would just race
    # again). The caller should treat the file as immutable for the upload.
    size = file_path.stat().st_size
    base_headers: dict[str, str] = {
        "Tus-Resumable": TUS_VERSION,
        "Upload-Metadata": upload_metadata_header,
    }
    # No Authorization header: nginx proxies /uploads/ straight to tusd, which
    # forwards only Upload-Metadata to the hooks, and the signed envelope in it
    # is the authorisation (backend tus_signing). A bearer here only handed the
    # access token to tusd for nothing (audit 2026-11-08).

    create_url = _absolute(server_url, tus_endpoint)

    # Same trust store as ApiClient, or a corporate root CA would let the
    # session sign in and then fail every upload over 100 MB.
    with httpx.Client(timeout=timeout, verify=_ssl_context()) as cli:
        # 1. Create.
        create_headers = {**base_headers, "Upload-Length": str(size)}
        resp = cli.post(create_url, headers=create_headers)
        if resp.status_code not in (201, 200):
            raise TusError(
                f"TUS create failed: HTTP {resp.status_code} {resp.text[:200]}",
                status_code=resp.status_code,
            )
        location = resp.headers.get("Location")
        if not location:
            raise TusError("TUS create response missing Location header")
        # Force the upload URL onto OUR origin (scheme+host). A proxy that
        # forwards X-Forwarded-Proto: http makes tusd emit an http:// Location;
        # PATCHing it 308-redirects to https and the upload dies. See
        # _same_origin. (Handles full-URL, root-relative, and bare-relative
        # Locations - superset of the old _absolute resolution.)
        upload_url = _same_origin(server_url, location)
        if on_created is not None:
            on_created(upload_url)

        # 2. Stream chunks (with resume on failure).
        _send_from(cli, upload_url, base_headers, file_path, size, 0, chunk_size, on_progress)

    return upload_url


def resume_tus(
    *,
    upload_url: str,
    upload_metadata_header: str,
    file_path: Path,
    chunk_size: int = DEFAULT_CHUNK,
    on_progress: Optional[Callable[[int, int], None]] = None,
    timeout: float = 120.0,
) -> str:
    """Continue an upload ``upload_tus`` created, from the offset the server
    reports. Raises ``TusError`` with the HEAD's status when the server no
    longer has it (404/410), and with none while it cannot be reached."""
    size = file_path.stat().st_size
    base_headers = {"Tus-Resumable": TUS_VERSION, "Upload-Metadata": upload_metadata_header}
    with httpx.Client(timeout=timeout, verify=_ssl_context()) as cli:
        offset = _offset_now(cli, upload_url, base_headers)
        if offset is None:
            raise TusError("TUS resume failed: the server did not answer")
        if on_progress is not None:
            on_progress(offset, size)
        _send_from(cli, upload_url, base_headers, file_path, size, offset, chunk_size, on_progress)
    return upload_url


def terminate_tus(upload_url: str, *, timeout: float = 10.0) -> None:
    """Tell the server an upload ``upload_tus`` created is abandoned (tus
    termination). Its post-terminate hook marks the file row deleted and
    releases the quota reservation; left alone, the row stays 'uploading' and
    holds back the share's announcement until the stale-upload sweep. Best
    effort: the sweep still covers an answer that never comes."""
    try:
        with httpx.Client(timeout=timeout, verify=_ssl_context()) as cli:
            resp = cli.delete(upload_url, headers={"Tus-Resumable": TUS_VERSION})
        if resp.status_code not in (204, 200, 404, 410):
            logger.warning("TUS terminate answered HTTP %s", resp.status_code)
    except httpx.HTTPError as exc:
        logger.warning("TUS terminate failed: %s", exc)


def _send_from(
    cli: httpx.Client,
    upload_url: str,
    base_headers: dict[str, str],
    file_path: Path,
    size: int,
    offset: int,
    chunk_size: int,
    on_progress: Optional[Callable[[int, int], None]],
) -> None:
    with file_path.open("rb") as fh:
        while offset < size:
            fh.seek(offset)
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            patch_headers = {
                **base_headers,
                "Upload-Offset": str(offset),
                "Content-Type": "application/offset+octet-stream",
            }
            offset = _send_chunk_with_retry(
                cli=cli,
                upload_url=upload_url,
                chunk=chunk,
                headers=patch_headers,
                base_headers=base_headers,
                expected_offset=offset,
                last=offset + len(chunk) >= size,
            )
            if on_progress is not None:
                on_progress(offset, size)


def _offset_now(cli: httpx.Client, upload_url: str, base_headers: dict[str, str]) -> Optional[int]:
    """The server's ``Upload-Offset``, or None while it cannot be reached
    (transport error, 5xx). Any other answer than 200 raises with its status:
    404/410 mean the server no longer has the upload."""
    try:
        head = cli.head(upload_url, headers=base_headers)
    except httpx.HTTPError as e:
        logger.warning("tus HEAD transport error: %s", e)
        return None
    if head.status_code >= 500:
        logger.warning("tus HEAD got HTTP %d", head.status_code)
        return None
    raw = head.headers.get("Upload-Offset", "")
    if head.status_code != 200 or not raw.isdigit():
        raise TusError(f"TUS resync HEAD failed: HTTP {head.status_code}", status_code=head.status_code)
    return int(raw)


def _send_chunk_with_retry(
    *,
    cli: httpx.Client,
    upload_url: str,
    chunk: bytes,
    headers: dict[str, str],
    base_headers: dict[str, str],
    expected_offset: int,
    last: bool = False,
) -> int:
    """PATCH one chunk, up to MAX_RETRIES attempts ``BACKOFF_SECONDS`` apart.
    Before every new attempt a HEAD asks where the upload stands, so what the
    server kept of a failed attempt is not sent twice. Returns the new offset.
    """
    for attempt in range(MAX_RETRIES):
        if attempt:
            time.sleep(BACKOFF_SECONDS[attempt - 1])
            actual = _offset_now(cli, upload_url, base_headers)
            if actual is None:
                continue  # still unreachable: wait longer
            if expected_offset < actual <= expected_offset + len(chunk):
                # A transport error dropped the PATCH mid-chunk after tusd had
                # already persisted part of it. Resume from where the server
                # actually is - the caller re-seeks + re-slices the file from
                # any returned offset, so the persisted bytes aren't re-sent.
                return actual
            if actual != expected_offset:
                # Offset moved backwards or past the end of this chunk - a
                # genuine desync we can't safely resume from.
                raise TusError(
                    f"TUS offset drift: server says {actual}, client expected {expected_offset}. Aborting upload."
                )
        try:
            resp = cli.patch(upload_url, content=chunk, headers=headers)
        except httpx.HTTPError as e:
            logger.warning("tus PATCH transport error (attempt %d/%d): %s", attempt + 1, MAX_RETRIES, e)
            continue

        if resp.status_code == 204:
            return int(resp.headers.get("Upload-Offset", expected_offset + len(chunk)))

        if resp.status_code in (409, 423, 460, 502, 503, 504):
            # 502/503/504: nginx while tusd is unreachable (an in-app update
            # recreates it); 409/460: offset mismatch; 423: an earlier PATCH
            # still holds the upload. All transient: the HEAD before the next
            # attempt finds where the server is. Not 500: tusd answers it when
            # the pre-finish hook refuses the upload after storing the last
            # chunk, and the HEAD would then find every byte there and call a
            # refused upload done.
            logger.warning(
                "tus PATCH got HTTP %d (attempt %d/%d); retrying",
                resp.status_code,
                attempt + 1,
                MAX_RETRIES,
            )
            continue

        # Server-side hard failure - don't retry, surface the body.
        raise TusError(
            f"TUS PATCH failed: HTTP {resp.status_code} {resp.text[:200]}",
            status_code=resp.status_code,
            refused_at_end=last,
        )

    raise TusError(f"TUS PATCH failed after {MAX_RETRIES} attempts at offset {expected_offset}")
