"""File records - create / finalize / delete.

Storage layout: ``{STORAGE_ROOT}/{yyyy}/{mm}/{file_id}.bin``
                e.g. /data/files/2026/05/abc-123-...-def.bin

Finalize uses ``shutil.move`` so it works whether STORAGE_ROOT and
TUS_UPLOAD_DIR are on the same filesystem (atomic rename) or not
(fall back to copy + unlink). Docker bind mounts often appear as
distinct filesystems inside the container, hence the fallback.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import or_, update
from sqlalchemy.orm import Session

from ..config import settings
from ..middleware.errors import AppError
from ..models.audit_log import AuditEventType, AuditLog
from ..models.download_log import DownloadLog
from ..models.file import File, FileApprovalState, FileState
from ..models.share import Share, ShareState
from ..models.user import User
from ..utils.columns import declared_width
from ..utils.dbresult import updated_rows
from ..utils.paths import BIDI_CONTROLS, safe_relative_dir
from ..utils.timeutil import utc_now
from .audit import record_audit_event
from .quota import release_bytes
from .storage_backend import get_storage_backend

logger = logging.getLogger("fileheron.file")

_FILENAME_MAX = declared_width(File.__table__.c.original_filename)
_MIME_MAX = declared_width(File.__table__.c.mime_type)
_RELATIVE_DIR_MAX = declared_width(File.__table__.c.relative_dir)


def _downloadable_rows(db: Session, share_id: str) -> list[File]:
    """The share's `clean`, approved rows, in the bulk ZIP's member order.

    The order is TOTAL, not just `created_at`: files uploaded in the same second
    tie, and MariaDB is free to break a tie differently between two queries. The
    bulk ZIP is resumable, which means the same share must lay its members out
    identically on every request - a reordering mid-resume would splice two
    archives into a corrupt one (audit 2026-07-30)."""
    return (
        db.query(File)
        .filter(
            File.share_id == share_id,
            File.state == FileState.clean,
            # A file still awaiting its own four-eyes decision is not part of
            # the archive. This is the recipient-facing artifact and the public
            # link consumes it too, so the exclusion is unconditional rather
            # than viewer-dependent - a per-viewer member list would also make
            # the ZIP non-reproducible and break resume.
            File.approval_state == FileApprovalState.approved,
        )
        .order_by(File.created_at.asc(), File.id.asc())
        .all()
    )


def downloadable_files(db: Session, share_id: str) -> list[File]:
    """The `clean` files of a share whose bytes are actually present in storage -
    the set a bulk-ZIP download includes. Scanning / infected / deleted files
    are skipped (not an error); a row whose bytes are missing is skipped +
    logged, because a member that fails to open mid-stream corrupts the archive.

    Presence is asked for the whole share at once (`StorageBackend.existing`):
    on S3 one listing page answers for up to 1,000 members, where a HEAD per
    file cost a 5,000-file share minutes before the ZIP URL was minted, again
    before its first byte and again on every resume (audit B2-11)."""
    rows = _downloadable_rows(db, share_id)
    present = get_storage_backend().existing(f.storage_path for f in rows if f.storage_path)
    out: list[File] = []
    for f in rows:
        if f.storage_path in present:
            out.append(f)
        else:
            logger.error("downloadable_files: %s missing in storage: %r", f.id, f.storage_path)
    return out


def has_downloadable_files(db: Session, share_id: str) -> bool:
    """Whether `downloadable_files` would return anything - the pre-flight of
    the ZIP mint and the public download ticket. It stops at the first file
    whose bytes are present, so a share costs one storage request, not one per
    member."""
    backend = get_storage_backend()
    return any(f.storage_path and backend.exists(f.storage_path) for f in _downloadable_rows(db, share_id))


def display_order(files: list[File]) -> list[File]:
    """The order a share's files are LISTED in: top-level files first, then by
    folder and name (case-insensitive), with the id as the final tiebreaker.
    `Share.files` has no ORDER BY of its own, and neither had the public link
    page's query, so the same share could list its files differently from one
    request to the next. The bulk ZIP keeps its own (created_at, id) order -
    see `downloadable_files` - because its bytes are pinned for resume."""
    return sorted(
        files,
        key=lambda f: (
            f.relative_dir is not None,
            (f.relative_dir or "").casefold(),
            f.original_filename.casefold(),
            f.id,
        ),
    )


def assert_state_servable(file: File) -> None:
    """The AV/state gate every byte-serving route applies: only a `clean` file
    is served - never uploading, deleted, quarantined or still-unscanned bytes.
    One copy, after the two public-link routes re-implemented the ladder inline
    (audit 2026-11-07)."""
    if file.state == FileState.uploading:
        raise AppError(409, "STILL_UPLOADING", "File hasn't finished uploading yet.")
    if file.state == FileState.deleted:
        raise AppError(410, "FILE_DELETED", "File has been deleted.")
    if file.state == FileState.infected:
        raise AppError(410, "FILE_INFECTED", "File was quarantined.")
    if file.state == FileState.ready_unscanned:
        raise AppError(425, "SCAN_IN_PROGRESS", "Antivirus scan still in progress; try again shortly.")


def assert_state_previewable(file: File) -> None:
    """The preview gate, which is stricter than the download gate.

    `av_unscanned` files are `clean` - the state means "no verdict", not "a
    clean verdict": clamd clamps MaxFileSize to ~2 GiB, so anything larger is
    marked clean-but-unscanned and served with a badge. The download path can
    do that, because the user is choosing to take a file they were told was not
    scanned. Preview is different: the bytes are rendered INLINE, into the
    browser's PDF/image viewer, on a path an anonymous public-link visitor can
    reach with one click - and the trust model behind the previewable-type
    allowlist assumed clamd had read them (audit #2).
    """
    assert_state_servable(file)
    if getattr(file, "av_unscanned", False):
        raise AppError(
            409,
            "FILE_NOT_SCANNED",
            "The virus scanner could not check this file (too large, encrypted "
            "or beyond its limits), so it can't be previewed in the browser. "
            "Download it and check it locally.",
        )


def safe_original_filename(name: str) -> str:
    """Reduce a client-supplied filename to a safe leaf: strip any directory
    components (both / and \\ - a Windows client may send back-slashes), drop
    control/NUL chars, and map the traversal specials ('', '.', '..') to a
    placeholder. Prevents a path-traversal payload from ever being persisted,
    so no downstream consumer (the desktop 'Save all', a ZIP entry name, a
    Content-Disposition header) can be tricked into escaping its target dir
    (audit H4, backend defense-in-depth). The bidi formatting characters go
    too (`utils/paths.BIDI_CONTROLS`), so every surface shows the name in its
    real order (audit C1-09)."""
    leaf = (name or "").replace("\\", "/").split("/")[-1]
    leaf = "".join(ch for ch in leaf if ch >= " " and ch not in BIDI_CONTROLS).strip()
    if leaf in ("", ".", ".."):
        return "file"
    return leaf[:_FILENAME_MAX]


def create_pending(
    db: Session,
    *,
    share: Share,
    uploader: User,
    original_filename: str,
    mime_type: str,
    size_bytes: int,
    relative_dir: str | None = None,
) -> File:
    """Insert a `files` row in state=uploading. Returns the row (caller
    commits).

    `relative_dir` is the folder the file was dropped from (folder uploads);
    it is stored only as `utils/paths.py::safe_relative_dir` leaves it, and
    `original_filename` stays a bare leaf either way.

    A file landing on a share that was four-eyes-gated and is ALREADY past its
    decision needs its own review before recipients can reach it - otherwise the
    owner appends to an approved share and the payload ships unreviewed. While
    the share is still `pending_approval` the pending decision covers it, so it
    arrives `approved` and the share-level gate does the work.
    """
    # Read under the share's row lock, which `share.approve_share` takes before
    # reading the files: an upload created while the share was being approved
    # was written `approved` (it still looked pending) and shipped unreviewed
    # after the flip (audit 2026-12, B3-07).
    db.refresh(share, with_for_update=True)
    needs_review = share.approval_was_required and share.state == ShareState.active
    record = File(
        share_id=share.id,
        original_filename=safe_original_filename(original_filename),
        relative_dir=safe_relative_dir(relative_dir, width=_RELATIVE_DIR_MAX),
        mime_type=(mime_type or "application/octet-stream")[:_MIME_MAX],
        size_bytes=size_bytes,
        state=FileState.uploading,
        approval_state=(FileApprovalState.pending_review if needs_review else FileApprovalState.approved),
        uploaded_by_id=uploader.id,
    )
    db.add(record)
    db.flush()
    return record


def finalize_to_disk(db: Session, *, file: File, tus_upload_id: str, request=None) -> Path | None:
    """Move the tusd working file into permanent storage. Update the row's
    state, storage_path, finalized_at, and clear tus_upload_id.

    Returns None, having moved nothing, when another upload of the same file
    already claimed the row.

    The tusd working file is at ``{TUS_UPLOAD_DIR}/{tus_upload_id}``. (No
    extension; tusd uses raw binary names.)

    Side effects:
    - Creates target subdirectories if needed.
    - Atomic rename when TUS_UPLOAD_DIR and STORAGE_ROOT share a
      filesystem; otherwise shutil.move falls back to copy + unlink
      (Docker bind mounts often look cross-device inside the
      container even on the same host disk - Errno 18 EXDEV).
    """
    src = Path(settings.TUS_UPLOAD_DIR) / tus_upload_id
    if not src.is_file():
        # tusd's retry of this upload's own hook after the move went through
        # and the commit that followed was lost: the working file is consumed,
        # the bytes sit whole at the locator this upload claimed. Finish the
        # file - answering UPLOAD_MISSING left it `uploading` for the stale
        # sweep while the uploader had been told it succeeded (B2-07).
        if file.tus_upload_id == tus_upload_id and stored_whole(file):
            mark_finalized(db, file=file, when=utc_now(), request=request)
            return Path(file.storage_path or "")
        # tusd may store metadata as `<id>.info`. The data file is just <id>.
        # If neither exists, the upload didn't actually land - bail out.
        raise AppError(500, "UPLOAD_MISSING", f"tusd upload {tus_upload_id} not found on disk.")

    # The bytes on disk must be the bytes this row authorised. pre-finish checks
    # the size tusd REPORTS; this checks the file itself, because post-finish
    # carries no proof of having come through pre-finish: anything that reached
    # /api/internal/* with one valid envelope of its own could name ANOTHER
    # in-flight upload's id and attach those bytes to its file. A working file
    # truncated on disk is refused the same way. Nothing has moved yet, so the
    # row stays `uploading` for the sweepers to reclaim.
    on_disk = src.stat().st_size
    if on_disk != file.size_bytes:
        record_audit_event(
            db,
            event_type=AuditEventType.upload_size_mismatch,
            actor_user_id=file.uploaded_by_id,
            target_type="file",
            target_id=file.id,
            metadata={
                "expected_bytes": file.size_bytes,
                "on_disk_bytes": on_disk,
                "tus_upload_id": tus_upload_id,
            },
            request=request,
        )
        # The AppError below rolls the request back; the evidence must survive it.
        db.commit()
        raise AppError(
            413,
            "FINAL_SIZE_MISMATCH",
            f"The tus file is {on_disk} bytes; {file.size_bytes} were authorised.",
        )

    when = utc_now()
    backend = get_storage_backend()
    # A retry of this upload's hook reuses the locator its claim recorded (below).
    locator = file.storage_path or backend.generate_locator(file.id, when)

    # Write the intended locator DOWN before moving the bytes, and commit it.
    #
    # `backend.finalize` consumes the tusd working file - a rename on the same
    # filesystem, a copy+unlink across one. It is irreversible. Doing it before
    # any commit meant a commit failure right after (a DB blip, a lock timeout,
    # the connection dropping) left the bytes sitting at `locator` while the row
    # still said `uploading` with `storage_path=NULL`. Nothing could find them
    # again: the sweeper looks for tusd working files, which are gone;
    # reclaim_orphaned_files walks `files` rows, which point nowhere. The
    # uploader's quota stayed charged for bytes no one could serve or delete
    # (audit 2026-07-30).
    #
    # Recording the intent first makes the failure recoverable: the row now
    # names the locator, so the orphan sweeper has something to act on whichever
    # side of the move the failure lands.
    #
    # The same write CLAIMS the row for this upload. Pre-create is idempotent
    # (accepted residual #1), so one file can have two tus uploads, and the state
    # flips only after the move: a second post-finish arriving mid-copy passed
    # its caller's state check, wrote this same locator and moved its own bytes
    # over the first, under the scan the first one queued. Only the hook whose
    # conditional UPDATE lands may touch storage - and tusd's retry of the
    # claiming upload's own hook lands again, or a move that failed after the
    # claim left the row `uploading` for good while the client saw success.
    # (`handle_pre_finish` refuses to restamp a claimed row, so no other upload
    # can pass as this one.)
    claimed = updated_rows(
        db.execute(
            update(File)
            .where(
                File.id == file.id,
                File.state == FileState.uploading,
                or_(File.storage_path.is_(None), File.tus_upload_id == tus_upload_id),
            )
            .values(storage_path=locator, tus_upload_id=tus_upload_id)
            .execution_options(synchronize_session=False)
        )
    )
    # COMMIT, not flush. A flush is invisible to everyone outside this
    # transaction, so the "recording the intent first makes the failure
    # recoverable" above was not true: a rollback took the locator with it and
    # left the bytes exactly as orphaned as before - while the tusd working
    # file, the only other way to find them, had already been consumed by the
    # move (audit #2). Committed, the row names the locator, so
    # `cleanup_stale_uploads` finds an `uploading` row past its retention
    # window: it completes the upload when the locator holds all of its bytes
    # (a commit lost after the move), and deletes a partial copy.
    #
    # Safe to commit here: the caller (tus_hooks.handle_post_finish) has
    # nothing else pending - `tus_upload_id` was committed by the pre-finish
    # hook - so this commits the locator and only the locator.
    db.commit()
    if not claimed:
        logger.warning(
            "finalize: file %s is not waiting for tusd upload %s (another upload claimed it, or it left "
            "`uploading`); nothing moved",
            file.id,
            tus_upload_id,
        )
        return None
    file.storage_path = locator

    backend.finalize(str(src), locator)

    # tusd also writes a sidecar .info - clean it up.
    info_sidecar = src.with_suffix(".info")
    if info_sidecar.is_file():
        try:
            info_sidecar.unlink()
        except OSError:
            pass

    mark_finalized(db, file=file, when=when, request=request)
    return Path(locator)


def stored_whole(file: File) -> bool:
    """True when the row's committed locator holds exactly the bytes it was
    authorised for: finalize's move finished, whatever came after it did not."""
    if not file.storage_path:
        return False
    backend = get_storage_backend()
    try:
        return backend.exists(file.storage_path) and backend.size(file.storage_path) == file.size_bytes
    except Exception:
        logger.warning("could not size %s for file %s", file.storage_path, file.id, exc_info=True)
        return False


def mark_finalized(db: Session, *, file: File, when: datetime, request=None, completed_by: str | None = None) -> None:
    """The flip that ends an upload: `ready_unscanned` + the audit row. Flushes,
    never commits; the caller commits and enqueues the scan."""
    file.finalized_at = when
    file.state = FileState.ready_unscanned
    file.tus_upload_id = None
    db.flush()
    metadata: dict = {"size_bytes": file.size_bytes, "filename": file.original_filename}
    if completed_by:
        metadata["completed_by"] = completed_by
    record_audit_event(
        db,
        event_type=AuditEventType.file_finalized,
        actor_user_id=file.uploaded_by_id,
        target_type="file",
        target_id=file.id,
        metadata=metadata,
        request=request,
    )
    logger.info("file finalized id=%s locator=%s size=%d", file.id, file.storage_path, file.size_bytes)


def hard_delete(
    db: Session,
    *,
    file: File,
    reason: str = "user_request",
    actor_user_id: int | None = None,
    request=None,
    purge: bool = True,
    allow_quarantined: bool = False,
) -> str | None:
    """Hard-delete from disk + DB row marker.

    Refuses an `infected` row with `409 FILE_QUARANTINED` unless
    `allow_quarantined=True`: the row's locator is the quarantine copy, and
    only right-to-erasure and the config-import identity purge may destroy it
    outside `quarantine_admin.purge`.

    With `purge=False` the bytes are NOT unlinked; the locator is returned and
    the caller must unlink it AFTER committing. That is the ordering v2.5.0
    established for share expiry and the one to prefer: unlinking first means a
    commit that then fails (a lock-wait timeout, a dropped connection) rolls the
    row back to `clean` with a `storage_path` pointing at nothing - the file
    shows as present in the admin browser, a download 500s out of FileResponse,
    and the next sweep releases the same bytes from the quota counter a second
    time (audit #2).

    `purge=True` (the default) keeps the old ordering where the caller must
    learn that an unlink FAILED before it does anything else: GDPR erasure, so
    it does not write a receipt claiming the data is gone, and the config-import
    purge, which reports per-user outcomes. Everything else - the interactive
    delete routes and the orphan-reclaim cron - defers (audit #2 cross-check
    corrected this note, which named a single caller).

    `actor_user_id` defaults to the uploader (a self-service delete); pass an
    admin's id for an admin-initiated delete so the audit records the real
    actor, not the file's owner.

    Raises OSError if the disk unlink fails - callers MUST decide whether
    to abort the surrounding transaction (e.g. GDPR erasure: stop, don't
    lie in the receipt PDF) or to swallow + audit + continue (e.g. cron
    expire: keep processing remaining shares). Pre-fix this function
    silently swallowed unlink failures, leaving file rows marked deleted
    while the bytes leaked on disk.
    """
    # Idempotency guard: a second hard_delete on an already-deleted file
    # would re-run release_bytes and double-credit the uploader's quota
    # (finding L11). Bail out - the row is already a deleted marker.
    if file.state == FileState.deleted:
        return None

    # Capture the pre-delete state so we don't double-release quota for
    # files that already went through quarantine (services/quarantine.py
    # released the bytes when it moved the file into ./data/quarantine/).
    was_infected = file.state == FileState.infected

    # An infected row's `storage_path` IS the quarantine copy - quarantine_file
    # rewrites it to the quarantine locator. Every interactive delete (the
    # share page, /admin/file-history, the user-detail file list) reached this
    # helper and unlinked that copy under a plain `file_deleted` audit row,
    # bypassing quarantine_admin.purge and its `file_quarantine_purged`
    # receipt - the same evidence mark_deleted_for_expiry deliberately refuses
    # to hand out (docs/engineering/decisions.md accepted residual #4). Only a caller that MUST
    # destroy the bytes regardless - right-to-erasure and the config-import
    # identity purge - may opt in.
    if was_infected and not allow_quarantined:
        raise AppError(
            409,
            "FILE_QUARANTINED",
            "This file is in quarantine. Release or purge it from the Quarantine page instead of deleting it here.",
        )

    # Only release what was actually reserved. Quota is reserved at the tus
    # pre-create hook (tus_hooks.py) or by the direct-upload route - NOT by
    # /api/uploads/init, which just writes the `uploading` row. So a row that
    # was registered and then abandoned before tusd ever accepted a byte holds
    # no reservation, and releasing on delete pushed the Redis counter BELOW
    # true usage - repeatably, which is a quota bypass (audit 2026-07-30).
    #
    # `tus_upload_id` is the marker that pre-create ran, which is the same
    # discriminator cleanup_stale_uploads already documents for skipping the
    # release entirely. Anything past `uploading` reached a finalized state and
    # therefore reserved. If this is ever wrong in either direction, the hourly
    # quota_reconcile recomputes from disk and is the source of truth.
    reserved = file.state != FileState.uploading or file.tus_upload_id is not None

    deferred: str | None = None
    if file.storage_path:
        if purge:
            get_storage_backend().delete(file.storage_path)
        else:
            deferred = file.storage_path

    file.state = FileState.deleted
    db.flush()

    if not was_infected and reserved:
        release_bytes(user_id=file.uploaded_by_id, bytes_to_free=file.size_bytes)

    record_audit_event(
        db,
        event_type=AuditEventType.file_deleted,
        actor_user_id=actor_user_id if actor_user_id is not None else file.uploaded_by_id,
        target_type="file",
        target_id=file.id,
        metadata={"reason": reason, "size_bytes": file.size_bytes},
        request=request,
    )
    return deferred


def purge_locators(db: Session, locators: Sequence[str | None], *, reason: str) -> list[str]:
    """Unlink bytes AFTER the caller's commit. Returns the locators that could
    NOT be unlinked.

    Never raises - the rows are already committed as `deleted`, and raising
    would 500 a delete that has already happened. But it must not stay silent
    either: `reclaim_orphaned_files` works from DB rows and only looks at
    `clean`/`ready_unscanned` ones, so a `deleted` row's locator is unreachable
    the moment this fails. A log line is not durable (container stdout rotates,
    and a bare `logger.error` reaches neither `error_log` nor an alert), so each
    failure gets a `file_purge_failed` audit row - exactly what
    `purge_expired_bytes` has done since v2.5.0.

    This function's own docstring used to claim "a failure here leaks bytes
    that the orphan sweeper can still find" while the comment inside its except
    block said the opposite. The except block was right.
    """
    backend = get_storage_backend()
    failed: list[str] = []
    for locator in locators:
        if not locator:
            continue
        try:
            backend.delete(locator)
        except Exception:
            logger.exception(
                "deferred purge FAILED for %s - the row is deleted, so these bytes "
                "are now orphaned and no sweeper will find them",
                locator,
            )
            failed.append(locator)
            record_orphan_locator(db, locator=locator, reason=reason)
    return failed


def revoke_share_if_empty(
    db: Session,
    *,
    share_id: str,
    just_deleted_file_id: str,
    actor_user_id: int,
    request=None,
) -> None:
    """If the share has no remaining non-deleted files, revoke it (a share with
    nothing left to download is dead). Shared by owner-delete and admin-delete.
    Caller commits."""
    share = db.query(Share).filter(Share.id == share_id).one_or_none()
    if share is None or share.state != ShareState.active:
        return
    remaining = (
        db.query(File)
        .filter(
            File.share_id == share_id,
            File.state != FileState.deleted,
            File.id != just_deleted_file_id,
        )
        .count()
    )
    if remaining == 0:
        share.state = ShareState.revoked
        share.terminated_at = utc_now()
        record_audit_event(
            db,
            event_type=AuditEventType.share_revoked,
            actor_user_id=actor_user_id,
            target_type="share",
            target_id=share.id,
            metadata={"reason": "last_file_deleted"},
            request=request,
        )


# (locator, uploader_id, size_bytes) queued for purge after the caller commits.
# `locator` is None for an infected file: its bytes were MOVED to quarantine and
# its quota already released, so both must be left alone.
PurgeEntry = tuple[str | None, int, int]


def has_recent_counted_download(db: Session, *, file_id: str, user_id: int, within_hours: int) -> bool:
    """Whether this user already paid for a download of this file recently.

    The evidence a ranged continuation needs on the AUTHENTICATED path. The
    public path uses a short Redis mark (browser resumes happen in seconds), but
    the desktop client can pause a download and resume it the next day, so this
    is measured in hours and read from `download_log` - a durable row written
    when the download was counted. It survives a Redis restart, and it grants
    nothing at all to a caller who never downloaded the file (audit 2026-07-30,
    the authenticated sibling of flow-publiclink-7)."""
    cutoff = utc_now() - timedelta(hours=max(1, within_hours))
    return (
        db.query(DownloadLog.id)
        .filter(
            DownloadLog.file_id == file_id,
            DownloadLog.accessed_by_user_id == user_id,
            DownloadLog.accessed_at >= cutoff,
        )
        .first()
        is not None
    )


def mark_deleted_for_expiry(db: Session, *, file: File) -> PurgeEntry | None:
    """Phase 1 of expiring a file: flip the row to `deleted` and audit it,
    inside the CALLER'S transaction. Returns what phase 2 must purge, or None
    if the file was already deleted.

    Nothing irreversible happens here. `delete_file_for_expiry`, which this
    replaces, unlinked the bytes and released the Redis quota counter BEFORE the
    caller's commit - so a commit failure left a row still marked `clean` whose
    bytes were already gone (silent data loss the UI could not show), and the
    next run released the same bytes a second time. The hourly cron was
    restructured for exactly this in audit M14; the owner-driven paths were not
    (audit 2026-07-30)."""
    if file.state == FileState.deleted:
        return None

    # An infected file already had its bytes moved to quarantine and its quota
    # released by services/quarantine.py; re-releasing here would double-credit
    # the uploader (mirrors the hard_delete guard above, finding L11).
    was_infected = file.state == FileState.infected
    entry: PurgeEntry = (
        None if was_infected else file.storage_path,
        file.uploaded_by_id,
        file.size_bytes,
    )

    file.state = FileState.deleted
    db.flush()

    record_audit_event(
        db,
        event_type=AuditEventType.file_expired,
        actor_user_id=None,
        target_type="file",
        target_id=file.id,
        metadata={"size_bytes": file.size_bytes, "filename": file.original_filename},
    )
    return entry


# audit_log.target_id is String(64); this used to clip to 255, i.e. FOUR times
# the column width, so a locator longer than the column raised DataError under
# MariaDB strict mode - and record_orphan_locator's own `except` swallowed it,
# losing the durable orphan trace its docstring says a log line cannot replace.
# The default local locator (~60 chars) fits; a longer STORAGE_ROOT or an S3
# prefix does not.
# Reading the width off the column rather than repeating 64 is the point: a clip
# to the wrong width is the same bug with a longer fuse. `declared_width` raises
# at import if the column ever loses its width, rather than shipping the no-op
# clip that `s[:None]` would be.
_AUDIT_TARGET_ID_MAX: int = declared_width(AuditLog.__table__.c.target_id)


def record_orphan_locator(db: Session, *, locator: str, reason: str) -> None:
    """Leave a durable trace of bytes that failed to unlink.

    `reclaim_orphaned_files` works from DB rows, and the row is already
    `deleted` by the time a purge runs - so without this the locator is
    unreachable and the bytes leak silently, charged to nobody and visible to
    no one. Commits on its own: it runs after the caller's transaction closed."""
    try:
        record_audit_event(
            db,
            event_type=AuditEventType.file_purge_failed,
            actor_user_id=None,
            target_type="file_bytes",
            target_id=locator[:_AUDIT_TARGET_ID_MAX],
            metadata={"locator": locator, "reason": reason},
        )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("could not record orphan locator %s", locator)


def purge_expired_bytes(db: Session, entries: list[PurgeEntry], *, reason: str) -> int:
    """Phase 2: unlink bytes and release quota. MUST run only after the
    caller's commit succeeded - both effects are irreversible and neither is
    transactional. Returns how many entries were processed; a failed unlink is
    recorded as an orphan locator rather than raised, so one bad file does not
    abort the rest."""
    backend = get_storage_backend()
    for locator, uploader_id, size_bytes in entries:
        if locator is None:
            continue  # infected: bytes are in quarantine, quota already released
        try:
            backend.delete(locator)
        except Exception:
            logger.exception(
                "post-commit byte purge failed locator=%s - recording for reclaim",
                locator,
            )
            record_orphan_locator(db, locator=locator, reason=reason)
        # Released either way: the row is already `deleted`, so the quota must
        # stop counting it whether or not the unlink landed.
        release_bytes(user_id=uploader_id, bytes_to_free=size_bytes)
    return len(entries)
