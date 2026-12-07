"""Upload endpoints - TUS-init + small-file direct multipart."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.routing import APIRoute
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..config import settings
from ..dependencies import get_actor, get_db, require_scope
from ..middleware.errors import AppError
from ..models.file import File as FileRow
from ..models.file import FileState
from ..models.share import ShareState
from ..models.user import User
from ..schemas.upload import DirectUploadResponse, UploadInitRequest, UploadInitResponse
from ..services import file as file_svc
from ..services import quota as quota_svc
from ..services import share as share_svc
from ..services import storage_guard, upload_liveness
from ..services import tus_signing as ts_svc
from ..services.storage_backend import get_storage_backend
from ..services.tus_signing import UploadEnvelope
from ..utils.dbresult import updated_rows
from ..utils.timeutil import utc_now

router = APIRouter(prefix="/api/uploads", tags=["uploads"])
logger = logging.getLogger("fileheron.uploads")


@router.post("/init", response_model=UploadInitResponse)
def init_upload(
    payload: UploadInitRequest,
    user: User = Depends(require_scope("files:upload")),
    db: Session = Depends(get_db),
) -> UploadInitResponse:
    """Authorise an upload. Returns a signed envelope the client embeds in
    Upload-Metadata. tusd validates on every hook by re-HMAC-ing."""
    share = share_svc.get_share_or_404(db, payload.share_id)
    if share.state not in (ShareState.active, ShareState.pending_approval):
        # The owner may keep assembling a share that's awaiting approval.
        raise AppError(409, "SHARE_NOT_ACTIVE", "Share is not active.")
    if share.created_by_id != user.id:
        raise AppError(403, "FORBIDDEN", "Only the share owner can upload to it.")

    from ..services import maintenance as maintenance_svc

    maintenance_svc.refuse_if_maintenance(db, kind="upload")
    storage_guard.refuse_if_critical_low(db)

    # Pre-flight quota check (best-effort; pre-create hook re-checks).
    quota_limit = user.quota_bytes if user.quota_bytes is not None else 0
    if quota_limit > 0 and quota_svc.used_bytes(user_id=user.id) + payload.size_bytes > quota_limit:
        raise AppError(
            413,
            "QUOTA_EXCEEDED",
            "This upload would exceed your storage quota.",
            details={"quota_bytes": user.quota_bytes},
        )

    file_row = file_svc.create_pending(
        db,
        share=share,
        uploader=user,
        original_filename=payload.filename,
        mime_type=payload.mime_type,
        size_bytes=payload.size_bytes,
        relative_dir=payload.relative_dir,
    )
    db.commit()

    envelope_exp = int(time.time()) + 3600  # 1h
    envelope: UploadEnvelope = {
        "v": 1,
        "share_id": share.id,
        "file_id": file_row.id,
        "owner_user_id": user.id,
        "filename": payload.filename,
        "mime_type": payload.mime_type,
        "max_size": payload.size_bytes,
        "exp": envelope_exp,
    }
    payload_b64, sig = ts_svc.sign_envelope(envelope)
    metadata_header = ts_svc.build_upload_metadata_header(
        payload_b64=payload_b64, sig_hex=sig, filename=payload.filename
    )

    return UploadInitResponse(
        file_id=file_row.id,
        tus_endpoint=settings.TUS_PUBLIC_BASE,
        upload_metadata_header=metadata_header,
        expires_at=datetime.fromtimestamp(envelope_exp, tz=timezone.utc),
    )


def _absorb(sha, out, chunk: bytes) -> None:
    """Hash + persist one chunk. Split out so it can be handed to a thread."""
    sha.update(chunk)
    out.write(chunk)


def _uploader_id(request: Request) -> int | None:
    """Who is sending this body, resolved the way the route's own dependency
    will (`get_actor`) - None when that would refuse, and the route answers."""
    from ..database import SessionLocal

    db = SessionLocal()
    try:
        return get_actor(request, request.headers.get("authorization"), db).id
    except Exception:
        return None
    finally:
        db.close()


class _MarksUploadInFlight(APIRoute):
    """Marks the uploader's direct upload as in flight while its body arrives.

    The handler cannot do it: FastAPI reads the whole multipart body before any
    dependency or handler runs, so by the time they do the transfer is over -
    and until then nothing said a file was coming, and the share's announcement
    went out without it (upload_liveness, C2-04). The mark is refreshed as
    chunks arrive and cleared once the handler is done (its row is committed or
    the upload failed)."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def _handler(request: Request) -> Response:
            user_id = await run_in_threadpool(_uploader_id, request)
            mark = await run_in_threadpool(upload_liveness.direct_upload_started, user_id) if user_id else None
            if user_id is None or mark is None:
                return await handler(request)
            inner = request.receive
            refreshed = time.monotonic()

            async def receive():
                nonlocal refreshed
                message = await inner()
                if time.monotonic() - refreshed >= upload_liveness.DIRECT_MARK_REFRESH_SEC:
                    refreshed = time.monotonic()
                    await run_in_threadpool(upload_liveness.direct_upload_alive, user_id, mark)
                return message

            try:
                return await handler(Request(request.scope, receive))
            finally:
                await run_in_threadpool(upload_liveness.direct_upload_finished, user_id, mark)

        return _handler


# Its own router, only to give the one route its route class; included into
# `router` below, so the path is unchanged.
_direct_router = APIRouter(route_class=_MarksUploadInFlight)


def _abandon(db: Session, *, file_id: str, locator: str | None, user_id: int, reserved: int) -> None:
    """End a direct upload that failed after its row was committed: the row
    goes `deleted`, whatever reached the locator is removed, the reservation is
    given back. Best effort - the caller is already raising. A row this cannot
    end is left `uploading` for cleanup_stale_uploads, which reaps it: the bytes
    are gone, so it is not whole."""
    try:
        db.rollback()
        db.execute(
            update(FileRow)
            .where(FileRow.id == file_id, FileRow.state == FileState.uploading)
            .values(state=FileState.deleted)
            .execution_options(synchronize_session=False)
        )
        db.commit()
    except Exception:
        logger.warning("direct upload: could not end row %s", file_id, exc_info=True)
        db.rollback()
    if locator:
        file_svc.purge_locators(db, [locator], reason="direct_upload_failed")
        try:
            db.commit()
        except Exception:
            db.rollback()
    if reserved:
        try:
            quota_svc.release_bytes(user_id=user_id, bytes_to_free=reserved)
        except Exception:
            logger.warning("direct upload: could not release reservation")


@_direct_router.post("/direct", response_model=DirectUploadResponse, status_code=status.HTTP_201_CREATED)
async def direct_upload(
    share_id: str = Form(...),
    file: UploadFile = File(...),
    relative_dir: str | None = Form(default=None, max_length=4096),
    user: User = Depends(require_scope("files:upload")),
    db: Session = Depends(get_db),
) -> DirectUploadResponse:
    """Multipart upload for files <= MAX_DIRECT_UPLOAD_BYTES. Single
    round-trip; for scripts that don't want a TUS dependency.
    Files larger than the cap MUST go through /api/uploads/init + TUS."""
    share = share_svc.get_share_or_404(db, share_id)
    if share.state not in (ShareState.active, ShareState.pending_approval):
        # The owner may keep assembling a share that's awaiting approval.
        raise AppError(409, "SHARE_NOT_ACTIVE", "Share is not active.")
    if share.created_by_id != user.id:
        raise AppError(403, "FORBIDDEN", "Only the share owner can upload to it.")

    from ..services import maintenance as maintenance_svc

    maintenance_svc.refuse_if_maintenance(db, kind="upload")
    storage_guard.refuse_if_critical_low(db)

    # Pre-flight, as /init does. The real reservation has to wait for the read
    # (the size is only known then), but a user already AT their quota used to
    # stream the whole body - up to the admin cap - to be told no. Zero is the
    # only size usable here: Content-Length over-reports a multipart body.
    quota_limit = user.quota_bytes if user.quota_bytes is not None else 0
    if quota_limit > 0 and quota_svc.used_bytes(user_id=user.id) >= quota_limit:
        raise AppError(
            413,
            "QUOTA_EXCEEDED",
            "This upload would exceed your storage quota.",
            details={"quota_bytes": user.quota_bytes},
        )

    # Stream-check size as we read.
    import hashlib
    import os
    import tempfile

    from ..services import settings_registry

    cap = int(settings_registry.effective(db, settings_registry.K.MAX_DIRECT_UPLOAD_BYTES))
    received = 0
    reserved = 0
    sha = hashlib.sha256()
    when = utc_now()
    backend = get_storage_backend()

    Path(settings.TUS_UPLOAD_DIR).mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=settings.TUS_UPLOAD_DIR, suffix=".part")
    finalized = False
    locator = None
    file_id: str | None = None

    # Give the pooled DB connection back before reading the body. A client
    # trickling 100 MB up a slow link held a connection out of a 10+20 pool for
    # the whole transfer while doing no DB work at all, so a handful of slow
    # uploads could starve every other request until DB_POOL_TIMEOUT_SEC. The
    # session is reusable afterwards - it opens a fresh transaction on next use
    # - but `share` and `user` are detached by the close, so both are re-read
    # below, which also re-checks a share that may have been revoked mid-upload.
    user_id = user.id
    db.close()

    try:
        # Stream each chunk straight to the temp file so resident memory stays
        # bounded by the 1 MiB chunk size, NOT the (admin-tunable) size cap - a
        # list[bytes] buffer let a few concurrent direct uploads OOM-kill the
        # backend (audit M3/L15). Staged in TUS_UPLOAD_DIR so the local backend's
        # finalize is a same-filesystem rename.
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)  # 1 MiB
                if not chunk:
                    break
                received += len(chunk)
                if received > cap:
                    raise AppError(
                        413,
                        "DIRECT_UPLOAD_TOO_LARGE",
                        f"Direct upload limit is {cap} bytes; use TUS for larger files.",
                    )
                # sha.update + write are CPU/IO on the event loop. Per 1 MiB
                # chunk that is small, but across a 100 MB upload it adds up to
                # a noticeable stall for every other request, so hand each chunk
                # to a thread (audit 2026-07-30).
                await asyncio.to_thread(_absorb, sha, out, chunk)

        user = db.query(User).filter(User.id == user_id).one()
        share = share_svc.get_share_or_404(db, share_id)
        if share.state not in (ShareState.active, ShareState.pending_approval):
            raise AppError(409, "SHARE_NOT_ACTIVE", "Share is not active.")
        if share.created_by_id != user.id:
            raise AppError(403, "FORBIDDEN", "Only the share owner can upload to it.")

        quota_svc.reserve_bytes(db, user=user, additional_bytes=received)
        reserved = received

        file_row = file_svc.create_pending(
            db,
            share=share,
            uploader=user,
            original_filename=file.filename or "upload.bin",
            mime_type=file.content_type or "application/octet-stream",
            size_bytes=received,
            relative_dir=relative_dir,
        )
        locator = backend.generate_locator(file_row.id, when)
        # The row, naming its locator, is COMMITTED before the bytes move, as
        # tus's finalize does. `create_pending` holds the share's row lock
        # (approve_share takes it too, B3-07), and held across the move below -
        # a full copy, or an object-store upload - it queued this uploader's
        # parallel uploads to the share, and any approval of it, behind the
        # copy. Committed, the `uploading` row also holds the share's
        # announcement and its expiry while the copy runs, as a tus upload's
        # row does. A failure below ends the row (`_abandon`); a process that
        # dies leaves it to cleanup_stale_uploads, which finds it by the
        # locator.
        file_row.storage_path = locator
        file_id = file_row.id
        db.commit()

        # finalize() is the expensive one. The comment above claimed staging in
        # TUS_UPLOAD_DIR makes this a same-filesystem rename, but compose mounts
        # ./data/uploads and ./data/files as SEPARATE bind mounts - the
        # cross-device case docs/engineering/uploads.md documents - so shutil.move degrades to a
        # full copy of the whole file, and on the S3 backend it is a blocking
        # upload. Either way it must not run on the event loop.
        await asyncio.to_thread(backend.finalize, tmp_path, locator)
        finalized = True
    except Exception:
        # Release any reservation so a finalize/persist failure can't leak quota
        # against the user (audit L5). Before the commit above the DB row is
        # rolled back by get_db; after it, `_abandon` ends the row.
        if file_id is not None:
            _abandon(db, file_id=file_id, locator=locator, user_id=user_id, reserved=reserved)
        elif reserved:
            quota_svc.release_bytes(user_id=user_id, bytes_to_free=reserved)
        raise
    finally:
        if not finalized and os.path.exists(tmp_path):
            os.unlink(tmp_path)

    assert file_id is not None  # set before the move, which is the only way here
    # Conditional, like every flip out of `uploading`: the row was committed
    # before the move, so something else may have ended it meanwhile.
    sha256_hex = sha.hexdigest()
    try:
        flipped = updated_rows(
            db.execute(
                update(FileRow)
                .where(FileRow.id == file_id, FileRow.state == FileState.uploading)
                .values(state=FileState.ready_unscanned, sha256_hex=sha256_hex, finalized_at=when)
                .execution_options(synchronize_session=False)
            )
        )
        if not flipped:
            raise AppError(409, "SHARE_NOT_ACTIVE", "The share changed while the file was being stored.")
        db.commit()
    except Exception:
        # The bytes are on the storage backend and cannot roll back with the
        # transaction: end the row, drop them, give the reservation back
        # (audit #2) - the uploader is told the upload failed.
        _abandon(db, file_id=file_id, locator=locator, user_id=user_id, reserved=reserved)
        raise

    # Enqueue AV scan (Phase 5). Same path as the tusd post-finish hook.
    # `await` the async variant: this route is `async def`, and the
    # sync `enqueue` would otherwise have to detour around the running
    # loop. (See services/job_queue.py.)
    from ..services import job_queue

    try:
        await job_queue.aenqueue("av_scan_file", file_id)
    except Exception:
        # The file is already committed; a Redis blip must not 500 a successful
        # upload. cleanup_stale_uploads re-enqueues scans for rows left in
        # ready_unscanned (mirrors the tus post-finish hook's swallow-and-log).
        logger.warning("av scan enqueue failed for %s; stale-upload cron will recover", file_id)

    return DirectUploadResponse(file_id=file_id, size_bytes=received, sha256_hex=sha256_hex)


router.include_router(_direct_router)
