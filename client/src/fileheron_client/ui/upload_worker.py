"""Per-file upload worker - v0.4.0 CTk port.

Replaces the v0.3.x ``UploadWorker(QThread)`` with a plain function
that wraps the existing ``run_with_progress`` async helper. The
direct-multipart vs TUS-resumable split is the same as before;
threading + UI marshalling lives in ``ui/_async.py``."""

from __future__ import annotations

import mimetypes
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .. import api as api_pkg
from ..api import ApiClient
from ..tus import TusError, resume_tus, terminate_tus, upload_tus
from ._async import run_with_progress, transfer_slot

# The backend's DEFAULT for `uploads.max_direct_bytes`. The live value comes
# from /api/config-public at sign-in (set_direct_upload_limit): an admin can
# lower it, and a client that kept deciding on this constant sent every file
# between the two limits as a direct upload the server then refused with 413.
DIRECT_LIMIT_BYTES = 100 * 1024 * 1024
_direct_limit_bytes = DIRECT_LIMIT_BYTES

# Files uploading at once, however many were picked. Every file in a batch used
# to start immediately - one thread and one connection each - so a 40-file
# share was 40 simultaneous uploads competing for one uplink, with every bar
# crawling and the batch as a whole no faster. Queued files show "Pending"
# until a slot frees.
MAX_PARALLEL_UPLOADS = 4
_UPLOAD_SLOTS = threading.BoundedSemaphore(MAX_PARALLEL_UPLOADS)


def set_direct_upload_limit(value: Optional[int]) -> None:
    """Adopt the instance's ceiling; anything unusable keeps the default."""
    global _direct_limit_bytes
    try:
        n = int(value) if value is not None else 0
    except TypeError, ValueError:
        n = 0
    _direct_limit_bytes = n if n > 0 else DIRECT_LIMIT_BYTES


def direct_upload_limit() -> int:
    return _direct_limit_bytes


# A private database rather than the module-level `mimetypes.guess_type`.
#
# `mimetypes.init()` merges the WINDOWS REGISTRY (HKEY_CLASSES_ROOT\.ext ->
# "Content Type") into the module database, so on the platform this client
# ships for the answer depends on whatever the uploader happens to have
# installed. Two colleagues uploading the same .pdf could record different MIME
# types, and the value is stored server-side and served back to everyone - so a
# machine with an odd registry entry mislabels a file for every recipient, in
# the browser as much as here. `MimeTypes()` builds from Python's own table
# only, which is the same table on every machine.
_MIME = mimetypes.MimeTypes()


def guess_mime(path: str) -> str:
    """Deterministic, machine-independent MIME type for an upload."""
    mime, _ = _MIME.guess_type(path)
    return mime or "application/octet-stream"


@dataclass(frozen=True)
class _Unfinished:
    file_id: str
    upload_url: str
    metadata: str
    size: int
    mtime_ns: int


# (share id, path) -> a resumable upload that failed, so a Retry continues it
# from the server's offset. It lived only inside one attempt, and adding the
# file again created a new file row and sent every byte again.
_UNFINISHED: dict[tuple[str, str], _Unfinished] = {}
_UNFINISHED_LOCK = threading.Lock()


class UploadCancelled(Exception):
    """The upload was stopped before it finished - a view's Cancel, or the end
    of the session. Not a failure."""


# The cancel Event of every upload this process has started and not yet seen
# end, once per upload. Uploads used to take no stop signal at all: they ran on
# behind a sign-out on their own connection, holding their _UPLOAD_SLOTS, so
# the next person signing in on that PC watched their own files sit at
# "Pending" behind invisible uploads into someone else's share.
_RUNNING: list[threading.Event] = []
# id() of the Events stop_all_uploads set: those uploads stay resumable.
_STOPPED: set[int] = set()
_RUNNING_LOCK = threading.Lock()


def uploads_running() -> bool:
    """Whether any upload is still running - closing the window or signing
    out asks first, since either ends them."""
    with _RUNNING_LOCK:
        return bool(_RUNNING)


def stop_all_uploads() -> None:
    """End the session's uploads (sign-out, session expiry), as downloads are
    paused then. Unlike a Cancel, a resumable upload stays in _UNFINISHED: the
    same file added to the same share again continues it."""
    with _RUNNING_LOCK:
        events = list(_RUNNING)
        _STOPPED.update(id(ev) for ev in events)
    for ev in events:
        ev.set()


def start_upload(
    root,
    api: ApiClient,
    *,
    share_id: str,
    file_path: Path,
    on_progress: Callable[[str, int, int], None],
    on_done: Callable[[str, str], None],
    on_failed: Callable[[str, str], None],
    cancel: Optional[threading.Event] = None,
    on_cancelled: Optional[Callable[[str], None]] = None,
):
    """Kick off a single file upload in a background thread. ``on_*``
    callbacks fire on the Tk main loop (via run_with_progress).

    All callbacks take ``path`` as their first arg so the caller can
    correlate concurrent uploads without juggling worker instances.

    Setting ``cancel`` (or ``stop_all_uploads``) stops the upload: at once
    while it waits for a slot, before its file row is created, and between
    the chunks of a resumable upload; it then ends in ``on_cancelled``. A
    direct upload already on the wire cannot be interrupted - it is at most
    the server's direct-upload ceiling - and finishes, in ``on_done``."""
    path_str = str(file_path)
    key = (share_id, path_str)
    cancel = cancel if cancel is not None else threading.Event()
    with _RUNNING_LOCK:
        _RUNNING.append(cancel)

    def _forget() -> None:
        with _UNFINISHED_LOCK:
            _UNFINISHED.pop(key, None)

    def _stopped() -> None:
        if cancel.is_set():
            raise UploadCancelled

    def _do(tick):
        try:
            with transfer_slot(_UPLOAD_SLOTS, _stopped):
                return _send(tick)
        except TusError as exc:
            if exc.refused_at_end:
                # The server holds every byte and refused to finish them (tusd's
                # pre-finish hook): continued, the upload would have nothing
                # left to send and look done, so a Retry starts a new one.
                _forget()
            raise
        except UploadCancelled:
            with _RUNNING_LOCK:
                kept = id(cancel) in _STOPPED
            if not kept:
                # A Cancel abandons it: never continued by a later Retry or by
                # adding the same file again, and ended on the server, whose
                # 'uploading' row would hold back the share's announcement
                # until the stale-upload sweep.
                with _UNFINISHED_LOCK:
                    abandoned = _UNFINISHED.pop(key, None)
                if abandoned is not None:
                    terminate_tus(abandoned.upload_url)
            raise
        finally:
            with _RUNNING_LOCK:
                _RUNNING.remove(cancel)
                if cancel not in _RUNNING:
                    _STOPPED.discard(id(cancel))

    def _send(tick):
        st = file_path.stat()
        size = st.st_size
        mime = guess_mime(path_str)
        if size <= direct_upload_limit():
            resp = api_pkg.upload_direct(
                api,
                share_id=share_id,
                file_path=file_path,
                mime_type=mime,
                on_progress=tick,
            )
            return resp.file_id

        def _chunked(done: int, total: int) -> None:
            # tus reports after every chunk: a cancel ends the upload there.
            # Not after the last one - those bytes are the finished file.
            if done < total:
                _stopped()
            tick(done, total)

        with _UNFINISHED_LOCK:
            earlier = _UNFINISHED.get(key)
        if earlier is not None and (earlier.size, earlier.mtime_ns) == (size, st.st_mtime_ns):
            try:
                resume_tus(
                    upload_url=earlier.upload_url,
                    upload_metadata_header=earlier.metadata,
                    file_path=file_path,
                    on_progress=_chunked,
                )
            except TusError as exc:
                if exc.status_code not in (404, 410):
                    raise  # not reachable yet: the next Retry continues it
            else:
                _forget()
                return earlier.file_id
        _stopped()  # before init: a cancelled upload leaves no file row behind
        init = api_pkg.upload_init(
            api,
            share_id=share_id,
            filename=file_path.name,
            size_bytes=size,
            mime_type=mime,
        )

        def _remember(upload_url: str) -> None:
            with _UNFINISHED_LOCK:
                _UNFINISHED[key] = _Unfinished(
                    init.file_id, upload_url, init.upload_metadata_header, size, st.st_mtime_ns
                )

        upload_tus(
            server_url=api.server_url,
            tus_endpoint=init.tus_endpoint,
            upload_metadata_header=init.upload_metadata_header,
            file_path=file_path,
            on_progress=_chunked,
            on_created=_remember,
        )
        _forget()
        return init.file_id

    def _on_tick(done, total):
        on_progress(path_str, done, total)

    def _on_done(file_id):
        on_done(path_str, file_id)

    def _on_failed(exc):
        if isinstance(exc, UploadCancelled):
            if on_cancelled is not None:
                on_cancelled(path_str)
            return
        msg = exc.localized() if hasattr(exc, "localized") else str(exc)
        on_failed(path_str, msg)

    return run_with_progress(
        root,
        _do,
        on_progress=_on_tick,
        on_done=_on_done,
        on_failed=_on_failed,
    )
