"""Hourly: tell the people a share is for that it expires in approximately
24 hours - by mail the sender and whoever was addressed by name, in the bell
the members of a group it went to and, for a client's upload, the staff.

Idempotency: each share carries `expiring_notified_at`. We pick up only
shares with that column NULL whose `expires_at` falls in the (now+24h,
now+25h) window. The 25h ceiling keeps us from re-firing on shares
created with a 24h-and-a-bit expiry that the previous run already
notified about; the NULL check is the durable barrier.

Failures during dispatch are caught + logged so a single bad recipient
doesn't poison the whole batch - and the column is only marked once
the per-share dispatch loop completes (best-effort but bounded).
"""

from __future__ import annotations

import logging
from datetime import timedelta

from ..database import SessionLocal
from ..models.group_member import GroupMember
from ..models.notification import NotificationCategory
from ..models.share import Share, ShareKind, ShareState
from ..models.share_recipient import ShareRecipient
from ..models.user import User, UserRole
from ..services import notification as notif_svc
from ..services.cron_tracker import exc_summary, mark_failed, track_cron
from ..utils.timeutil import utc_now

logger = logging.getLogger("fileheron.workers.share_expiring")


@track_cron("share_expiring_24h_warning")
async def share_expiring_24h_warning(_ctx) -> dict:
    """Find active shares expiring in (now+24h, now+25h) without a prior
    notification, dispatch share_expiring to recipients + sender, mark
    expiring_notified_at."""
    db = SessionLocal()
    notified_shares = 0
    notified_users = 0
    dispatch_failures = 0
    commit_failures = 0
    first_error: str | None = None
    try:
        now = utc_now()
        # Warn ~24h ahead. The window width tracks this cron's configured cadence
        # so no share slips through the band between runs (v1.28.0: cadence is
        # admin-tunable). expiring_notified_at still prevents double-notifying.
        from ..services import cron_schedule as cron_sched

        width = max(60, cron_sched.effective_cadence_minutes(db, "share_expiring_24h_warning"))
        lower = now + timedelta(hours=24)
        upper = now + timedelta(hours=24, minutes=width)
        shares = (
            db.query(Share)
            .filter(
                Share.state == ShareState.active,
                Share.expiring_notified_at.is_(None),
                Share.expires_at >= lower,
                Share.expires_at <= upper,
            )
            .all()
        )

        # Bulk-load recipients for every share + every candidate user in a
        # few queries (was per-share recipients + per-recipient user lookups).
        #
        # Who is MAILED: the sender and the people addressed by name. Who is
        # told in the BELL only: the members of a group it was sent to, and for
        # a client's upload the staff - a 50-member group would otherwise be 50
        # mails. They used to be told nothing, though groups are the usual way
        # to reach a customer's people and the company is who a client's upload
        # is for.
        share_ids = [s.id for s in shares]
        recipients_by_share: dict[str, list[int]] = {}
        group_ids_by_share: dict[str, list[int]] = {}
        if share_ids:
            for r in db.query(ShareRecipient).filter(ShareRecipient.share_id.in_(share_ids)).all():
                if r.recipient_user_id is not None:
                    recipients_by_share.setdefault(r.share_id, []).append(r.recipient_user_id)
                elif r.recipient_group_id is not None:
                    group_ids_by_share.setdefault(r.share_id, []).append(r.recipient_group_id)

        members_by_group: dict[int, list[int]] = {}
        all_group_ids = {gid for ids in group_ids_by_share.values() for gid in ids}
        if all_group_ids:
            for gid, uid in db.query(GroupMember.group_id, GroupMember.user_id).filter(
                GroupMember.group_id.in_(all_group_ids)
            ):
                members_by_group.setdefault(gid, []).append(uid)
        staff_ids: list[int] = []
        if any(s.kind == ShareKind.inbound for s in shares):
            staff_ids = [
                uid
                for (uid,) in db.query(User.id).filter(
                    User.role.in_([UserRole.employee, UserRole.admin]), User.is_disabled.is_(False)
                )
            ]

        all_user_ids = {s.created_by_id for s in shares}
        for ids in recipients_by_share.values():
            all_user_ids.update(ids)
        for ids in members_by_group.values():
            all_user_ids.update(ids)
        all_user_ids.update(staff_ids)
        users_by_id: dict[int, User] = (
            {u.id: u for u in db.query(User).filter(User.id.in_(all_user_ids)).all()} if all_user_ids else {}
        )

        from ..services import site as site_svc

        site_url = site_svc.get_site_url(db)

        for share in shares:
            mailed_ids: set[int] = {share.created_by_id}
            mailed_ids.update(recipients_by_share.get(share.id, []))
            bell_only_ids: set[int] = set(staff_ids) if share.kind == ShareKind.inbound else set()
            for gid in group_ids_by_share.get(share.id, []):
                bell_only_ids.update(members_by_group.get(gid, []))
            bell_only_ids -= mailed_ids

            share_url = f"{site_url}/share/{share.id}"
            payload = {
                "subject": share.subject,
                "expires_at": share.expires_at,
                "share_url": share_url,
            }
            for uid in sorted(mailed_ids | bell_only_ids):
                user = users_by_id.get(uid)
                if user is None or user.is_disabled:
                    continue
                payload_for_user = dict(payload)
                payload_for_user["recipient_name"] = user.display_name
                try:
                    notif_svc.dispatch(
                        db,
                        user=user,
                        category=NotificationCategory.share_expiring,
                        payload=payload_for_user,
                        link_url=share_url,
                        email_to=user.email if uid in mailed_ids else None,
                    )
                    notified_users += 1
                except Exception as exc:
                    dispatch_failures += 1
                    first_error = first_error or exc_summary(exc)
                    logger.exception(
                        "share_expiring dispatch failed for user=%d share=%s",
                        uid,
                        share.id,
                    )

            share.expiring_notified_at = now
            # Commit per-share so a downstream failure doesn't lose the
            # idempotency marker for shares we already notified about.
            try:
                db.commit()
                notified_shares += 1
            except Exception as exc:
                db.rollback()
                commit_failures += 1
                first_error = first_error or exc_summary(exc)
                logger.exception("share_expiring commit failed for share=%s", share.id)

        if notified_shares:
            logger.info(
                "share_expiring: notified %d shares, %d users",
                notified_shares,
                notified_users,
            )
        out = {
            "notified_shares": notified_shares,
            "notified_users": notified_users,
        }
        if dispatch_failures or commit_failures:
            return mark_failed(
                out,
                f"{dispatch_failures} warning(s) not dispatched, {commit_failures} commit(s) failed: {first_error}",
            )
        return out
    finally:
        db.close()
