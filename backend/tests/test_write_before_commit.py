"""Irreversible writes that happened before the transaction describing them.

data-11 / flow-upload-3  `finalize_to_disk` consumed the tusd working file - a
        rename, or a copy+unlink across filesystems - and only then set
        `storage_path` and flushed. A commit failure right after (a DB blip, a
        lock timeout, a dropped connection) left the bytes at the locator with
        the row still saying `uploading` and `storage_path=NULL`. Nothing could
        find them again: the abandoned-upload sweeper looks for tusd working
        files, which are gone, and reclaim_orphaned_files walks `files` rows,
        which pointed nowhere. The uploader stayed charged for bytes no one
        could serve or delete.

data-10 / flow-inbound-9  the same shape for inbound attachments: the blob went
        to the storage backend, the row was added, and the commit belonged to
        run_poll several layers up. A rollback there orphaned the blob with no
        sweeper able to see it.

tests-18  `analytics._STORED_STATES` and `quota._used_bytes_query` each declared
        the same list with a comment on each saying to keep them in step. A
        convention, not a guarantee: divergence would make the admin storage
        totals and the quota charged to a user disagree, with nothing failing.

admin-11 / dos-7  `_daily` materialised every row in the window to produce ~90
        integers.

From the 2026-07-30 audit.
"""

from __future__ import annotations

from app.database import run_after_rollback
from app.services import analytics, quota
from app.services import file as file_svc

# --- data-11 / flow-upload-3 -------------------------------------------------


def test_at_the_moment_the_bytes_move_the_row_names_the_locator_and_is_not_yet_servable(
    db, make_user, tmp_path, monkeypatch
):
    """Ordering is the whole fix, on both sides: the row names the locator
    before the irreversible move, and is marked ready only after it. Asked of
    the row at the moment the bytes move, where it was once asked of the
    position of two lines in the source. That the locator also survives a
    failed commit is test_erasure_and_finalize_durability.py."""
    from pathlib import Path

    from app.config import settings
    from app.models.file import File, FileState
    from app.models.share import Share, ShareKind, ShareState
    from app.models.user import UserRole
    from app.services import storage_backend as sb

    tus_dir = tmp_path / "tus"
    tus_dir.mkdir()
    monkeypatch.setattr(settings, "TUS_UPLOAD_DIR", str(tus_dir))
    monkeypatch.setattr(settings, "STORAGE_ROOT", str(tmp_path / "files"))
    owner = make_user(email="up@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.flush()
    row = File(
        id="00000000-0000-0000-0000-0000000wbc01",
        share_id=share.id,
        original_filename="a.bin",
        mime_type="application/octet-stream",
        size_bytes=4,
        state=FileState.uploading,
        uploaded_by_id=owner.id,
    )
    db.add(row)
    db.commit()
    (tus_dir / "up1").write_bytes(b"DATA")

    backend = sb.get_storage_backend()
    real_finalize = backend.finalize
    at_the_move: dict = {}

    def moving(src: str, locator: str) -> None:
        stored = db.query(File.storage_path, File.state).filter(File.id == row.id).one()
        at_the_move.update(recorded=stored[0], state=stored[1], locator=locator)
        real_finalize(src, locator)

    monkeypatch.setattr(backend, "finalize", moving)
    file_svc.finalize_to_disk(db, file=row, tus_upload_id="up1")
    db.commit()

    assert at_the_move["recorded"] == at_the_move["locator"], "the bytes moved before the row knew where to"
    assert at_the_move["state"] == FileState.uploading, "the file was servable before its bytes were there"
    db.refresh(row)
    assert (row.state, Path(row.storage_path).read_bytes()) == (FileState.ready_unscanned, b"DATA")


# --- data-10 / flow-inbound-9 ------------------------------------------------


def test_a_rolled_back_session_fires_the_compensation(db):
    """The real shape: inbound_mail writes the blob, adds the row, and the
    commit belongs to run_poll several layers up. When that commit never
    happens, the compensation has to fire."""
    from app.models.user import User, UserRole
    from app.utils.crypto import argon2_hash, normalize_email

    fired = []
    # after_rollback only fires when there is an actual DBAPI transaction to
    # roll back, so the session needs UNCOMMITTED work - which is exactly the
    # situation this hook exists for.
    db.add(
        User(
            email=normalize_email("pending@test.local"),
            password_hash=argon2_hash("x"),
            display_name="Pending",
            role=UserRole.employee,
        )
    )
    db.flush()
    run_after_rollback(db, lambda: fired.append("dropped"))
    db.rollback()
    assert fired == ["dropped"], "the orphaned blob would have been left behind"


def test_a_committed_session_does_not(db, make_user):
    """Control: compensating a successful write would delete live data."""
    fired = []
    make_user(email="x@test.local")
    run_after_rollback(db, lambda: fired.append("dropped"))
    db.commit()
    assert fired == []


_MAIL_WITH_ATTACHMENT = (
    b"From: Bob <bob@example.com>\r\n"
    b"To: inbox@files.example\r\n"
    b"Subject: doc\r\n"
    b"Message-ID: <wbc-att@example.com>\r\n"
    b"MIME-Version: 1.0\r\n"
    b'Content-Type: multipart/mixed; boundary="B"\r\n'
    b"\r\n"
    b"--B\r\n"
    b"Content-Type: text/plain\r\n"
    b"\r\n"
    b"see attached\r\n"
    b"--B\r\n"
    b"Content-Type: application/pdf\r\n"
    b'Content-Disposition: attachment; filename="report.pdf"\r\n'
    b"Content-Transfer-Encoding: base64\r\n"
    b"\r\n"
    b"JVBERi0xLjQK\r\n"
    b"--B--\r\n"
)


def _ingest_one_attachment(db, monkeypatch, tmp_path):
    from app.config import settings
    from app.models.inbound_attachment import InboundAttachment
    from app.services import av_scan, inbound_mail, inbound_parse
    from app.services import settings as settings_svc
    from app.services import storage_backend as sb

    settings_svc.set_value(db, key=settings_svc.Keys.IMAP_REQUIRE_KNOWN_SENDER, value="false", actor=None)
    db.commit()
    monkeypatch.setattr(settings, "STORAGE_ROOT", str(tmp_path / "files"))
    monkeypatch.setattr(av_scan, "scan_stream", lambda _fh: av_scan.ScanResult(state="clean", signature=None, raw="ok"))
    monkeypatch.setattr(av_scan, "scan_path", lambda _p: av_scan.ScanResult(state="clean", signature=None, raw="ok"))
    msg = inbound_mail.ingest(db, inbound_parse.parse(_MAIL_WITH_ATTACHMENT), uid=1, uidvalidity=1)
    db.flush()
    att = db.query(InboundAttachment).filter_by(message_id=msg.id).one()
    backend = sb.get_storage_backend()
    assert backend.exists(att.storage_key), "vacuity: the attachment's bytes are on the storage backend"
    return backend, att.storage_key


def test_an_inbound_attachment_whose_poll_never_commits_leaves_no_blob(db, monkeypatch, tmp_path):
    """The commit belongs to run_poll, several layers above the store. This
    read the module's source for the hook's name; nothing ever rolled one back."""
    backend, key = _ingest_one_attachment(db, monkeypatch, tmp_path)

    db.rollback()

    assert not backend.exists(key), "an inbound attachment blob was orphaned by a failed poll commit"


def test_a_committed_inbound_attachment_keeps_its_blob(db, monkeypatch, tmp_path):
    backend, key = _ingest_one_attachment(db, monkeypatch, tmp_path)

    db.commit()
    db.rollback()  # a later, unrelated rollback on the same session

    assert backend.exists(key)


# --- tests-18 ---------------------------------------------------------------


def test_the_stored_state_list_has_one_definition():
    """Not 'the two lists happen to be equal today' - the same object."""
    assert analytics._STORED_STATES is quota.STORED_STATES


def test_no_module_re_declares_the_stored_state_list_inline():
    """Generic, not scoped to `quota._used_bytes_query`.

    Scoping it to one function is why two more copies survived: `metrics.py`
    (the Prometheus storage gauge) and `quota_reconcile.py` (the authoritative
    DB sum that CORRECTS the Redis enforcement counter) each spelled the list
    out again. All three agreed on value, so nothing was wrong - until a sixth
    FileState would have had the reconciler fighting the enforcer every hour.

    Same lesson the roster projection and the migration-rerun scan record: a
    rule applied to the places someone thought of is rebuilt from scratch by
    the next person. Match the members, not a hand-list of files."""
    import ast
    import pathlib as _pl

    members = {s.name for s in quota.STORED_STATES}
    app_root = _pl.Path(quota.__file__).resolve().parent.parent

    # (module, binding) pairs that legitimately spell the members out.
    #
    # `quota.py` is the canonical definition itself.
    #
    # `_USABLE_FILE_STATES` answers a DIFFERENT question - "does any file keep
    # this share active" - and merely coincides with "does this file occupy
    # storage" today. Forcing them to share one symbol would mean a future
    # state that occupies storage without keeping a share active could not be
    # expressed. The coincidence is the trap here, so the exemption is by NAME:
    # a new inline copy under any other name still fails.
    exempt = {
        ("services/quota.py", "STORED_STATES"),
        ("workers/cleanup_stale_uploads.py", "_USABLE_FILE_STATES"),
    }

    def _bound_name(tree, target):
        for n in ast.walk(tree):
            if isinstance(n, ast.Assign) and n.value is target:
                t = n.targets[0]
                return t.id if isinstance(t, ast.Name) else None
        return None

    offenders = []
    for path in sorted(app_root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
                continue
            names = set()
            for el in node.elts:
                if isinstance(el, ast.Attribute) and isinstance(el.value, ast.Name) and el.value.id == "FileState":
                    names.add(el.attr)
            if names != members:
                continue
            rel = str(path.relative_to(app_root))
            if (rel, _bound_name(tree, node)) in exempt:
                continue
            offenders.append(f"{rel}:{node.lineno}")

    assert not offenders, (
        "these spell out the stored-state list inline instead of importing "
        f"quota.STORED_STATES, so they will drift the moment it changes: "
        f"{offenders}"
    )


def test_that_scan_can_actually_see_an_inline_copy():
    """Anti-vacuity: the matcher must recognise the shape it is hunting for.
    Without this, renaming `FileState` or reordering the members would leave
    the scan above green while examining nothing."""
    import ast

    members = {s.name for s in quota.STORED_STATES}
    literal = "[" + ", ".join(f"FileState.{m}" for m in sorted(members)) + "]"
    node = ast.parse(literal, mode="eval").body
    found = {
        el.attr
        for el in node.elts
        if isinstance(el, ast.Attribute) and isinstance(el.value, ast.Name) and el.value.id == "FileState"
    }
    assert found == members, "the inline-copy matcher no longer matches one"


# --- admin-11 / dos-7 -------------------------------------------------------


def test_the_daily_buckets_are_counted_in_chunks_and_by_the_sites_day(db, make_user, monkeypatch):
    """A 90-day window on a busy instance must not land in memory to produce
    ninety integers, and a day is the SITE's day. The function is run: it asks
    the database for chunks, never for every row, and puts a download made at
    23:30 UTC on the next day in Vienna. (Moving the bucketing into SQL was
    tried and reverted; the docstring of `_daily` says why.)"""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from sqlalchemy.orm import Query

    from app.models.download_log import DownloadLog
    from app.models.file import File, FileState
    from app.models.share import Share, ShareKind, ShareState
    from app.models.user import UserRole

    owner = make_user(email="o@test.local", role=UserRole.employee)
    share = Share(created_by_id=owner.id, kind=ShareKind.outbound, state=ShareState.active)
    db.add(share)
    db.flush()
    f = File(
        share_id=share.id,
        original_filename="a.bin",
        mime_type="application/octet-stream",
        size_bytes=1,
        state=FileState.clean,
        uploaded_by_id=owner.id,
    )
    db.add(f)
    db.flush()
    for when in (datetime(2026, 6, 1, 23, 30), datetime(2026, 6, 2, 8, 0), datetime(2026, 6, 2, 9, 0)):
        db.add(DownloadLog(file_id=f.id, share_id=share.id, accessed_by_user_id=owner.id, accessed_at=when))
    db.commit()

    chunks: list[int] = []
    real_yield_per = Query.yield_per

    def yield_per(self, count):
        chunks.append(count)
        return real_yield_per(self, count)

    def everything(self):
        raise AssertionError("the whole window was loaded to count it")

    monkeypatch.setattr(Query, "yield_per", yield_per)
    monkeypatch.setattr(Query, "all", everything)

    counts = analytics._daily(db, DownloadLog.accessed_at, start_dt=datetime(2026, 5, 1), tz=ZoneInfo("Europe/Vienna"))

    assert counts == {"2026-06-02": 3}
    assert chunks == [analytics._DAILY_CHUNK]
