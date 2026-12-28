"""Admin file-inventory query.

A read-only cross-user view that lists every file ever uploaded -
including deleted/expired/quarantined ones - joined with its parent
share, the uploader, and aggregated download stats from
`download_log`. Designed to be paginated, sortable, and filterable
without N+1 queries.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from ..models.download_log import DownloadLog
from ..models.file import File, FileState
from ..models.group import Group
from ..models.share import Share, ShareState
from ..models.share_recipient import ShareRecipient
from ..models.user import User
from ..utils.like import LIKE_ESCAPE, contains

VALID_SORT_COLUMNS = {
    "filename",
    "size",
    "state",
    "uploaded_at",
    "last_downloaded_at",
    "download_count",
}

# An orphan = bytes still on disk + counting quota, but the parent share is
# terminal. Excludes quarantine (infected, bytes in QUARANTINE_DIR). The ONE
# definition: File History's badge, its filter and the admin's Reclaim read it,
# and so does the nightly `reclaim_orphaned_files` cron - which once swept
# rejected shares while this list left them out, so Reclaim answered 409 for
# files the cron was about to free.
#
# `rejected` belongs here: rejection keeps the bytes on purpose so the owner can
# resubmit, but nothing reclaimed them if they never did. The cron's grace
# window is exactly the "did they come back?" period (audit 2026-07-30).
ORPHAN_FILE_STATES = (FileState.clean, FileState.ready_unscanned)
ORPHAN_SHARE_STATES = (ShareState.revoked, ShareState.deleted, ShareState.rejected)


def is_orphan(file: File, share: Share) -> bool:
    return file.state in ORPHAN_FILE_STATES and share.state in ORPHAN_SHARE_STATES


def _recipients_brief(user_recipients: list[User], group_recipients: list[Group]) -> dict:
    """Who a share went to, as facts: the first person, the first group, how
    many more. The page words them for its reader - the sentence built here
    read "Anna (client), Team (group), +2 more" on a German page too."""
    first_user = user_recipients[0] if user_recipients else None
    first_group = group_recipients[0] if group_recipients else None
    return {
        "user_name": first_user.display_name if first_user else None,
        "user_role": first_user.role.value if first_user else None,
        "group_name": first_group.name if first_group else None,
        "more": max(len(user_recipients) - 1, 0) + max(len(group_recipients) - 1, 0),
    }


def _format_recipients(brief: dict) -> str:
    """The same facts as one English line, for a reader of the API."""
    parts: list[str] = []
    if brief["user_name"] is not None:
        parts.append(f"{brief['user_name']} ({brief['user_role']})")
    if brief["group_name"] is not None:
        parts.append(f"{brief['group_name']} (group)")
    if brief["more"] > 0:
        parts.append(f"+{brief['more']} more")
    return ", ".join(parts) or "(none)"


def list_all_files(
    db: Session,
    *,
    q: str = "",
    state: str | None = None,
    uploader_id: int | None = None,
    share_state: str | None = None,
    orphaned: bool = False,
    include_inactive: bool = False,
    from_ts: datetime | None = None,
    to_ts: datetime | None = None,
    sort: str = "uploaded_at",
    direction: str = "desc",
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict], int]:
    """Return (rows, total). Each row is a dict with all the fields
    needed for `AdminFileItem` plus pre-formatted recipients_summary -
    the route handler maps it into the schema."""
    # Aggregate download_log ONCE in its own grouped subselect instead of
    # grouping the whole join. The outer query then has no GROUP BY, which is
    # what let `total` degenerate into a COUNT over a grouped join of every
    # file against every download row.
    dl = (
        select(
            DownloadLog.file_id.label("file_id"),
            func.max(DownloadLog.accessed_at).label("last_dl"),
            func.count(DownloadLog.id).label("dl_count"),
        )
        .group_by(DownloadLog.file_id)
        .subquery()
    )

    filters: list[ColumnElement[bool]] = []

    if q:
        like = contains(q)
        filters.append(
            File.original_filename.ilike(like, escape=LIKE_ESCAPE)
            | File.relative_dir.ilike(like, escape=LIKE_ESCAPE)
            | User.display_name.ilike(like, escape=LIKE_ESCAPE)
            | User.email.ilike(like, escape=LIKE_ESCAPE)
        )

    if state:
        valid = {s.value for s in FileState}
        if state in valid:
            filters.append(File.state == state)

    if share_state:
        valid_share = {s.value for s in ShareState}
        if share_state in valid_share:
            filters.append(Share.state == share_state)

    if orphaned:
        filters.append(File.state.in_(ORPHAN_FILE_STATES))
        filters.append(Share.state.in_(ORPHAN_SHARE_STATES))

    # Default view hides dead rows: deleted files + abandoned (failed-share)
    # uploads. Explicit state / share_state filters take precedence, so the
    # dropdowns can still surface them on demand.
    if not include_inactive:
        if not state:
            filters.append(File.state != FileState.deleted)
        if not share_state:
            filters.append(Share.state != ShareState.failed)

    if uploader_id is not None:
        filters.append(File.uploaded_by_id == uploader_id)

    if from_ts is not None:
        filters.append(File.created_at >= from_ts)
    if to_ts is not None:
        filters.append(File.created_at <= to_ts)

    def _joined(query):
        query = query.join(Share, Share.id == File.share_id).join(User, User.id == File.uploaded_by_id)
        for f in filters:
            query = query.filter(f)
        return query

    # Total without the limit/offset - and without the download join, which
    # contributes nothing to how many files match.
    total = _joined(db.query(func.count(File.id))).scalar() or 0

    base = _joined(db.query(File, Share, User, dl.c.last_dl, dl.c.dl_count)).outerjoin(dl, dl.c.file_id == File.id)

    sort_col = sort if sort in VALID_SORT_COLUMNS else "uploaded_at"
    direction = direction if direction in ("asc", "desc") else "desc"

    column_map = {
        "filename": File.original_filename,
        "size": File.size_bytes,
        "state": File.state,
        "uploaded_at": File.created_at,
        "last_downloaded_at": dl.c.last_dl,
        "download_count": func.coalesce(dl.c.dl_count, 0),
    }
    target = column_map[sort_col]
    order = target.asc() if direction == "asc" else target.desc()
    # File.id last: without a unique key, OFFSET pages over tied rows (same
    # second, same state, same size) overlap and skip on MariaDB.
    base = base.order_by(order, desc(File.created_at), desc(File.id))

    rows = base.offset((page - 1) * page_size).limit(page_size).all()

    # Bulk-load recipients for the page in one query.
    share_ids = [r[1].id for r in rows]
    recipient_rows = db.query(ShareRecipient).filter(ShareRecipient.share_id.in_(share_ids)).all() if share_ids else []
    rec_user_ids: set[int] = set()
    rec_group_ids: set[int] = set()
    for rr in recipient_rows:
        if rr.recipient_user_id is not None:
            rec_user_ids.add(rr.recipient_user_id)
        if rr.recipient_group_id is not None:
            rec_group_ids.add(rr.recipient_group_id)
    users_by_id = {u.id: u for u in db.query(User).filter(User.id.in_(rec_user_ids)).all()} if rec_user_ids else {}
    groups_by_id = {g.id: g for g in db.query(Group).filter(Group.id.in_(rec_group_ids)).all()} if rec_group_ids else {}
    recips_by_share: dict[str, tuple[list[User], list[Group]]] = {sid: ([], []) for sid in share_ids}
    for rr in recipient_rows:
        if rr.recipient_user_id is not None:
            u = users_by_id.get(rr.recipient_user_id)
            if u is not None:
                recips_by_share[rr.share_id][0].append(u)
        elif rr.recipient_group_id is not None:
            g = groups_by_id.get(rr.recipient_group_id)
            if g is not None:
                recips_by_share[rr.share_id][1].append(g)

    out: list[dict] = []
    for f, s, uploader, last_dl, dl_count in rows:
        urs, grs = recips_by_share.get(s.id, ([], []))
        brief = _recipients_brief(urs, grs)
        out.append(
            {
                "file_id": f.id,
                "filename": f.original_filename,
                "relative_dir": f.relative_dir,
                "size_bytes": f.size_bytes,
                "state": f.state.value,
                "share_id": s.id,
                "share_subject": s.subject,
                "share_state": s.state.value,
                "uploader": {
                    "id": uploader.id,
                    "display_name": uploader.display_name,
                    "email": uploader.email,
                    "role": uploader.role.value,
                },
                "recipients": brief,
                "recipients_summary": _format_recipients(brief),
                "uploaded_at": f.created_at,
                "last_downloaded_at": last_dl,
                "download_count": dl_count or 0,
                "is_orphaned": is_orphan(f, s),
            }
        )
    return out, total
