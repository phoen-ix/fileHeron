"""ClamAV scanning over the network.

Two scan paths:
- ``scan_path(abs_path)`` - sends ``zSCAN /abs/path\\0`` to clamd. clamd
  reads the file directly. Requires the file to be visible at the same
  absolute path inside the clamav container (we bind-mount ./data/files
  into both backend and clamav at /data/files, so this just works).
- ``scan_stream(file_handle)`` - INSTREAM: the worker reads the bytes and
  streams them. Used for object stores, encrypted files, and as the fallback
  when clamd cannot open a local file itself (``scan_stored``).

We deliberately do not pull in pyclamd / clamd. The protocol is small,
the error surface is narrow, and a 70-line dependency-free client is
easier to reason about than a wrapper that has its own quirks.
"""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass
from pathlib import Path

from ..config import settings

logger = logging.getLogger("fileheron.av_scan")

# Wall-clock ceiling on a single clamd request. 60 s was not enough for the
# workload this product accepts: clamd reads at roughly 100-300 MB/s on a
# shared bind mount, so anything past a few hundred MB reliably timed out,
# came back as state="error", and left the file stuck at ready_unscanned to be
# re-scanned hourly forever - the same file failing the same way every time
# (audit 2026-07-30). 30 min comfortably covers clamd's real ~2 GiB ceiling
# (see config.AV_MAX_SCAN_BYTES). The call now runs in a worker thread, so a
# long scan no longer blocks the event loop while it waits.
#
# This applies to SCANS ONLY. See PING_TIMEOUT_SEC below.
SOCKET_TIMEOUT_SEC = 1800.0

# Liveness/metadata probes get their own, short ceiling and MUST NOT inherit the
# scan timeout. routers/health.py calls ping() on every /api/health request, and
# that endpoint is anonymous and unthrottled - so when SOCKET_TIMEOUT_SEC was
# raised to 1800 s for scanning, each request against an UNRESPONSIVE clamd
# (connection accepted, no reply: busy mid-scan, or a blackholed host) began
# holding a worker thread for up to 30 minutes instead of 60 seconds. That was a
# regression introduced by the scan-timeout fix itself, and it turned an existing
# minor finding into a cheap unauthenticated resource-exhaustion primitive.
#
# A liveness probe has no legitimate reason to wait: clamd either answers PONG
# promptly or it is degraded, which is exactly what health reports.
PING_TIMEOUT_SEC = 5.0


@dataclass(frozen=True)
class ScanResult:
    """Result of a single scan request."""

    state: str  # "clean" | "infected" | "error"
    signature: str | None  # virus signature if infected
    raw: str  # full clamd reply line for the audit log


# clamd's "could not look inside" verdicts. `docker/clamav/clamd.conf` turns
# them on (AlertEncryptedArchive, AlertEncryptedDoc, AlertExceedsMax): with
# clamd's defaults a password-protected archive or document, an archive member
# past MaxFileSize, an archive nested past MaxRecursion or holding more than
# MaxFiles all came back "OK" - content clamd never read, stored as `clean`
# (audit 2026-12, B2-14). They name what clamd could not scan, not malware it
# found, so such a file is released as UNSCANNED (`av_unscanned`), never
# quarantined. The names, read from libclamav 1.5's strings:
# Heuristics.Encrypted.{Zip,RAR,7Zip,EGG,PDF,OLE2} and
# Heuristics.Limits.Exceeded.{MaxFileSize,MaxScanSize,MaxFiles,MaxRecursion,
# MaxScanTime,Email*}. Matched by prefix, so a new member of either family
# is covered; real malware in the same archive still wins, because clamd
# reports heuristics only when nothing else matched (HeuristicScanPrecedence
# stays off).
UNSCANNED_VERDICT_PREFIXES: dict[str, str] = {
    "Heuristics.Encrypted.": "encrypted_content",
    "Heuristics.Limits.Exceeded.": "exceeds_clamd_limits",
}


def unscanned_reason(signature: str | None) -> str | None:
    """The `av_unscanned` reason for a verdict that says clamd could not read
    the content, or None for a real detection."""
    for prefix, reason in UNSCANNED_VERDICT_PREFIXES.items():
        if signature and signature.startswith(prefix):
            return reason
    return None


class AVUnavailableError(Exception):
    """Raised when clamd is unreachable. Caller decides whether to retry
    (worker does) or to fall through to a permissive default."""


def _open_clamd_socket(timeout: float | None = None) -> socket.socket:
    """Connect to clamd. `timeout` defaults to the SCAN ceiling; probes pass
    PING_TIMEOUT_SEC so a hung clamd cannot pin a request thread."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(SOCKET_TIMEOUT_SEC if timeout is None else timeout)
    try:
        s.connect((settings.CLAMAV_HOST, settings.CLAMAV_PORT))
    except OSError as e:
        s.close()
        raise AVUnavailableError(f"cannot connect to {settings.CLAMAV_HOST}:{settings.CLAMAV_PORT}: {e}") from e
    return s


def _read_reply(s: socket.socket) -> str:
    """Read until clamd closes the connection or sends a NUL terminator."""
    chunks: list[bytes] = []
    while True:
        try:
            data = s.recv(4096)
        except TimeoutError:
            break
        if not data:
            break
        chunks.append(data)
        if b"\0" in data:
            break
    return b"".join(chunks).rstrip(b"\0").decode("utf-8", errors="replace").strip()


def _parse_reply(reply: str, prefix: str) -> ScanResult:
    """clamd `SCAN` and `INSTREAM` produce identical reply shapes:
    "<path>: OK"
    "<path>: <signature> FOUND"
    "<error>: ERROR"
    """
    raw = reply
    if reply.endswith(": OK"):
        return ScanResult(state="clean", signature=None, raw=raw)
    if reply.endswith(" FOUND"):
        # ".../foo: Eicar-Test-Signature FOUND"
        # Drop the path prefix + the trailing " FOUND".
        body = reply[: -len(" FOUND")]
        sig = body.split(": ", 1)[-1] if ": " in body else body
        return ScanResult(state="infected", signature=sig, raw=raw)
    return ScanResult(state="error", signature=None, raw=raw or f"{prefix} returned empty reply")


def scan_path(abs_path: str) -> ScanResult:
    """Ask clamd to scan a file at the given absolute path. The path must
    be visible inside the clamav container at the same absolute path.

    Raises AVUnavailableError if clamd is unreachable. All other failures (e.g.
    file unreadable to clamd) come back as ScanResult(state='error')."""
    if not Path(abs_path).is_file():
        return ScanResult(state="error", signature=None, raw=f"file not found: {abs_path}")
    if settings.AV_SKIP:
        return ScanResult(state="clean", signature=None, raw="AV_SKIP set")

    s = _open_clamd_socket()
    try:
        # zSCAN expects the path NUL-terminated; null-byte safe across
        # filenames with spaces.
        s.sendall(b"zSCAN " + abs_path.encode("utf-8") + b"\0")
        reply = _read_reply(s)
        return _parse_reply(reply, prefix=abs_path)
    finally:
        s.close()


_INSTREAM_CHUNK = 64 * 1024


def scan_stream(fh) -> ScanResult:
    """Scan a readable binary stream via clamd INSTREAM - used when the bytes
    aren't on a clamd-visible local path (object-store backends). `fh` is any
    object with ``.read(n)``.

    Caveat: INSTREAM is bounded by clamd's ``StreamMaxLength`` (default 25 MB).
    Operators using the s3 backend with larger files must raise it; a file that
    exceeds the limit comes back as ``state='error'`` (fail-safe - not served).

    That applies to the band between ``StreamMaxLength`` and clamd's own ~2 GiB
    ceiling. Past the ceiling the worker never gets here: ``av_scan_file``
    releases the file as ``av_unscanned`` without streaming it, because there is
    no verdict to be had and streaming multi-gigabyte objects out of the store
    to be rejected on arrival is pure waste."""
    import struct

    if settings.AV_SKIP:
        return ScanResult(state="clean", signature=None, raw="AV_SKIP set")

    s = _open_clamd_socket()
    try:
        try:
            s.sendall(b"zINSTREAM\0")
            while True:
                chunk = fh.read(_INSTREAM_CHUNK)
                if not chunk:
                    break
                s.sendall(struct.pack("!I", len(chunk)) + chunk)
            s.sendall(struct.pack("!I", 0))  # zero-length chunk terminates the stream
            reply = _read_reply(s)
            return _parse_reply(reply, prefix="stream")
        except OSError as e:
            # clamd closes the connection mid-stream once the bytes exceed
            # StreamMaxLength (or on any transport hiccup), so the next sendall
            # raises BrokenPipe/ConnectionReset/Timeout. Fail SAFE with
            # state='error' (the documented, not-served outcome) instead of
            # raising - otherwise a single oversize/hostile attachment aborts the
            # whole IMAP poll (and every other scan caller). Read clamd's parting
            # message if it sent one ("INSTREAM size limit exceeded").
            try:
                trailer = _read_reply(s)
            except OSError:
                trailer = ""
            logger.warning("INSTREAM scan transport error: %s (reply=%r)", e, trailer)
            return ScanResult(
                state="error",
                signature=None,
                raw=trailer or f"instream transport error: {e}",
            )
    finally:
        s.close()


# clamd's replies when IT cannot reach a file the worker can (its own uid, a
# path its container does not mount). All answer at once, so streaming after
# one never doubles a scan against job_timeout - a timeout or engine error does
# not match and is returned as is.
_CLAMD_OPEN_FAILURES = (
    "Access denied",
    "Permission denied",
    "lstat() failed",
    "Can't open file",
    "File path check failure",
)


def _clamd_could_not_open(result: ScanResult) -> bool:
    return result.state == "error" and any(m in result.raw for m in _CLAMD_OPEN_FAILURES)


def scan_stored(backend, locator: str, cipher=None) -> ScanResult:
    """Scan stored bytes the way their storage allows - the ONE entry point the
    scanners use.

    Plaintext on the local backend: clamd reads the shared mount (zero copy).
    Plaintext on an object store: INSTREAM. ENCRYPTED bytes: always INSTREAM
    over the decrypted stream - clamd's path scan would read ciphertext, find
    nothing, and answer "clean" for every file, which is antivirus switched off
    without a sound. `cipher` is services/file_encryption.StoredCipher or None."""
    if cipher is None:
        local = backend.local_path(locator)
        if local is not None:
            result = scan_path(local)
            if not _clamd_could_not_open(result):
                return result
            # clamd runs as its own user and reads the shared mount itself, so a
            # file it may not open (direct uploads were stored 0600 from v1.21.0
            # until v2.31.1) answered `error` on every retry - the file never left
            # ready_unscanned and its recipient mail never went out. The worker
            # owns the file and can stream it instead.
            logger.warning("av_scan: clamd could not open %s, streaming it: %s", local, result.raw)
        with backend.open(locator) as fh:
            return scan_stream(fh)
    from .file_encryption import open_plaintext

    with open_plaintext(backend, locator, cipher) as fh:
        return scan_stream(fh)


def ping() -> bool:
    """Healthcheck - returns True if clamd answers PONG.

    Short timeout on purpose: /api/health calls this anonymously on every
    request, so it must never inherit the 30-minute scan ceiling."""
    try:
        s = _open_clamd_socket(timeout=PING_TIMEOUT_SEC)
    except AVUnavailableError:
        return False
    try:
        s.sendall(b"zPING\0")
        return _read_reply(s).strip() == "PONG"
    finally:
        s.close()


def get_version() -> dict:
    """Ask clamd for its VERSION string + parse out daemon + sig info.

    Returns a dict shaped for the admin-UI ``AvStatusResponse`` schema:

        {
            "available": bool,
            "av_skip": bool,
            "version": str | None,        # e.g. "ClamAV 1.5.2"
            "sigs_version": str | None,   # e.g. "27543" (sig revision)
            "sigs_date": str | None,      # ctime-style, e.g. "Fri Apr 26 10:23:45 2026"
            "raw": str | None,            # full reply for debugging
            "error": str | None,          # populated when available=False
        }

    Short-circuits to ``available=False, av_skip=True`` when ``AV_SKIP``
    is set (dev / CI mode - no clamd running). Never raises; the admin
    surface always wants to render *something*."""
    if settings.AV_SKIP:
        return {
            "available": False,
            "av_skip": True,
            "version": None,
            "sigs_version": None,
            "sigs_date": None,
            "raw": None,
            "error": None,
        }
    try:
        s = _open_clamd_socket(timeout=PING_TIMEOUT_SEC)
    except AVUnavailableError as e:
        return {
            "available": False,
            "av_skip": False,
            "version": None,
            "sigs_version": None,
            "sigs_date": None,
            "raw": None,
            "error": str(e),
        }
    try:
        s.sendall(b"zVERSION\0")
        raw = _read_reply(s).strip()
    finally:
        s.close()
    # Format: "ClamAV <ver>/<sig_revision>/<ctime-date>", split on '/'.
    parts = [p.strip() for p in raw.split("/")]
    version = parts[0] if parts and parts[0] else None
    sigs_version = parts[1] if len(parts) > 1 and parts[1] else None
    sigs_date = parts[2] if len(parts) > 2 and parts[2] else None
    return {
        "available": bool(version),
        "av_skip": False,
        "version": version,
        "sigs_version": sigs_version,
        "sigs_date": sigs_date,
        "raw": raw or None,
        "error": None if version else "empty VERSION reply",
    }


def reload_signatures() -> dict:
    """Ask clamd to re-read its signature DB from disk. Useful after
    freshclam has fetched updates and we want them to land in the
    running engine without a container restart.

    Returns ``{"ok": bool, "av_skip": bool, "raw": str}``. Short-circuits
    on ``AV_SKIP``. Raises AVUnavailableError if clamd is unreachable - the
    router converts that into a 503 ``AV_UNAVAILABLE`` response."""
    if settings.AV_SKIP:
        return {"ok": False, "av_skip": True, "raw": "AV_SKIP set"}
    s = _open_clamd_socket()
    try:
        s.sendall(b"zRELOAD\0")
        raw = _read_reply(s).strip()
    finally:
        s.close()
    return {
        "ok": raw.upper().startswith("RELOAD"),
        "av_skip": False,
        "raw": raw,
    }
