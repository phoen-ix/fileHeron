"""Public-link lifecycle: create / unlock (password-gated) / counter
decrement / revoke.

Token format: 32 random urlsafe-base64 bytes (43 chars). Stored as
SHA-256 hex; the plaintext is shown to the creator exactly once.

Counter: `downloads_remaining` is the source of truth and is decremented
atomically via a conditional UPDATE (`WHERE downloads_remaining > 0`).
The session sees a fresh row only after re-querying - callers that
need the post-decrement value should re-fetch.

Password rate limit: per-(link, ip), counted from
`public_link_password_attempts` rows in the last
`PUBLIC_LINK_PASSWORD_WINDOW_SEC` window. Hitting the cap sets
`locked_until` on the link itself (so all IPs are blocked, not just the
attacking one) - defense against distributed brute-forcing - but ONLY
once the failures come from `MIN_DISTINCT_IPS_FOR_LOCK` distinct
addresses. That second condition is not a detail: without it, ten
guesses from one address lock the link for every legitimate recipient,
which is a denial of service dressed as a control (audit M5). This
docstring omitted it while the code 220 lines below enforced it.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import NamedTuple

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..middleware.errors import AppError
from ..models.audit_log import AuditEventType
from ..models.file import File
from ..models.notification import NotificationCategory
from ..models.public_link import PublicLink
from ..models.public_link_attempt import (
    PublicLinkAttempt,
    PublicLinkAttemptOutcome,
)
from ..models.share import Share, ShareState
from ..models.user import User, UserRole
from ..utils import signed_token
from ..utils.client_ip import source_of
from ..utils.columns import declared_width
from ..utils.crypto import (
    argon2_hash,
    argon2_verify,
    constant_time_equals,
    encrypt_setting,
    random_token,
    sha256_hex,
)
from ..utils.dbresult import updated_rows
from ..utils.timeutil import utc_now
from . import notification as notif_svc
from . import phrases, settings_registry
from . import site as site_svc
from .audit import record_audit_event

# Clipped at the WRITER, not at the router, so every caller is covered. This
# column is String(64) where the other four ip columns are String(45) - the
# exact reason a copy-pasted literal is dangerous and the width is derived.
_ATTEMPT_IP_MAX = declared_width(PublicLinkAttempt.__table__.c.ip)

logger = logging.getLogger("fileheron.public_link")


def public_url(db: Session, token: str) -> str:
    """The recipient-facing URL for a plaintext link token. The ONE builder:
    the create routes, the owner's metadata view and the mail to a recipient
    with no account all use it, and `mail_log` masks the same base path."""
    from ..config import settings

    return f"{site_svc.get_site_url(db)}{settings.PUBLIC_LINK_BASE_PATH}/{token}"


def stored_url(db: Session, link: PublicLink) -> str | None:
    """Rebuild a link's URL from its encrypted token, or None when it cannot be:
    a legacy row stored no ciphertext, or `JWT_SECRET` was rotated without
    re-encrypting. None, never a raise - callers render a fallback."""
    if not link.token_encrypted:
        return None
    from ..utils.crypto import decrypt_setting

    try:
        return public_url(db, decrypt_setting(link.token_encrypted))
    except Exception:
        logger.warning("decrypt_setting failed for public_link %s; URL not surfaced", link.id)
        return None


class CreatedLink(NamedTuple):
    record: PublicLink
    plaintext_token: str  # shown to creator once


def _assert_publishing_needs_no_review(db: Session, share: Share, actor: User, *, widening: bool = False) -> None:
    """A link - or a WIDER one - published past four-eyes review. Shared by
    `create_link` and `update_limit` (raising or removing a limit hands the same
    anonymous URL to more downloads than the approver saw)."""
    # Bolting a link onto a share that ALREADY cleared four-eyes turns an
    # approved named-recipient share into a world-readable URL with no second
    # review - the same escalation attaching a link while pending was fixed for,
    # one state later. An admin passes (they are the approver set's floor and can
    # already approve anything); the owner cannot self-serve it.
    if share.approval_was_required and share.state == ShareState.active and actor.role != UserRole.admin:
        raise AppError(
            409,
            "APPROVAL_REQUIRED",
            "Only an admin can raise or remove the download limit of an approved share's link."
            if widening
            else "This share was approved without a public link. Ask an admin to attach one.",
        )
    # A share that was never held can still be one the policy WOULD hold with
    # a link on it (scope `outbound_to_clients`, internal recipients only, or a
    # share older than the policy). Attaching the link is a new act of
    # publishing, made today, so today's policy is asked - unlike a file added
    # to an approved share, which is judged by the stored
    # `approval_was_required`. Admins pass as above; an exempt approver's own
    # share passes because `is_approval_required` already exempts it.
    if share.state == ShareState.active and not share.approval_was_required and actor.role != UserRole.admin:
        from . import share_approval as approval_svc

        if approval_svc.is_approval_required(db, share, with_public_link=True):
            raise AppError(
                409,
                "APPROVAL_REQUIRED",
                "Only an admin can raise or remove this link's download limit."
                if widening
                else "A public link on this share needs approval first. Ask an admin to attach one.",
            )


def create_link(
    db: Session,
    *,
    actor: User,
    share: Share,
    password: str | None,
    download_limit: int | None,
    notify_on_download: bool,
    slug: str | None = None,
    request=None,
) -> CreatedLink:
    """Create the (single) public link for a share. Refuses if the share
    is not in `active` state or already has a link.

    Caller commits."""
    # First, before anything is deleted: it used to run after the revoked
    # predecessor was already gone (audit 2026-11-08). The API schema refuses
    # it too (gt=0); service callers have no schema in front of them.
    if download_limit is not None and download_limit <= 0:
        raise AppError(400, "INVALID_DOWNLOAD_LIMIT", "download_limit must be a positive integer.")
    if not is_allowed_to_create(db, actor):
        raise AppError(
            403,
            "PUBLIC_LINK_NOT_ALLOWED",
            "Your administrator has restricted public-link creation.",
        )
    # `pending_approval` is allowed so an inline-public-link-on-create share that
    # the approval policy holds for review still gets its link attached; the link
    # stays unusable (assert_link_usable is active-only) until the share is approved.
    if share.state not in (ShareState.active, ShareState.pending_approval):
        raise AppError(409, "SHARE_NOT_ACTIVE", "Cannot create a public link for a non-active share.")
    if share.created_by_id != actor.id and actor.role != UserRole.admin:
        raise AppError(403, "FORBIDDEN", "Only the share owner or an admin can do that.")
    _assert_publishing_needs_no_review(db, share, actor)

    # `share_id` carries a plain UNIQUE constraint with no revoked-row
    # exclusion, so the table can hold exactly ONE row per share, revoked or
    # not. Filtering on `revoked_at IS NULL` here therefore let a re-create past
    # this friendly 409 and straight into an unhandled IntegrityError -> 500,
    # making "revoke and re-create" (which docs/engineering/public-links.md and the SPA both tell users
    # to do for legacy links) permanently impossible (audit 2026-07-30).
    #
    # Fixed by consuming the revoked row instead of colliding with it: the old
    # token_hash is already dead (assert_link_usable rejects revoked links), and
    # keeping the row would serve no purpose the audit log doesn't already
    # cover.
    existing = db.query(PublicLink).filter(PublicLink.share_id == share.id).one_or_none()
    if existing is not None and existing.revoked_at is None:
        raise AppError(
            409,
            "PUBLIC_LINK_EXISTS",
            "A public link already exists for this share. Revoke it first.",
        )
    if existing is not None:
        db.delete(existing)
        db.flush()

    plaintext = random_token(32)
    record = PublicLink(
        share_id=share.id,
        token_hash=sha256_hex(plaintext),
        # Fernet ciphertext lets the owner re-view the URL on share
        # detail; same crypto pattern as OIDC client_secret + TOTP.
        token_encrypted=encrypt_setting(plaintext),
        password_hash=argon2_hash(password) if password else None,
        download_limit=download_limit,
        downloads_remaining=download_limit,
        notify_on_download=notify_on_download,
        created_by_id=actor.id,
    )
    db.add(record)
    db.flush()
    record_audit_event(
        db,
        event_type=AuditEventType.public_link_created,
        actor_user_id=actor.id,
        target_type="public_link",
        target_id=record.id,
        metadata={
            "share_id": share.id,
            "has_password": password is not None,
            "download_limit": download_limit,
            "notify_on_download": notify_on_download,
        },
        request=request,
    )
    if slug and slug.strip():
        set_slug(db, actor=actor, share=share, link=record, raw=slug, request=request)
    return CreatedLink(record=record, plaintext_token=plaintext)


def get_active_link_for_share(db: Session, share_id: str) -> PublicLink | None:
    return db.query(PublicLink).filter(PublicLink.share_id == share_id, PublicLink.revoked_at.is_(None)).one_or_none()


SLUG_MIN, SLUG_MAX = 3, declared_width(PublicLink.slug)
_SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_WRITTEN_OUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def normalize_slug(raw: str) -> str:
    """The name a link's address carries, from what its sender typed: lowered,
    umlauts written out, everything that is not a-z or 0-9 turned into a hyphen
    ("Preisliste März" -> "preisliste-maerz"). Such an address survives every
    mail program and can be read aloud. Raises 400 LINK_NAME_INVALID when what
    is left is shorter than 3 or longer than 60 characters."""
    name = re.sub(r"[^a-z0-9]+", "-", raw.strip().lower().translate(_WRITTEN_OUT)).strip("-")
    if not (SLUG_MIN <= len(name) <= SLUG_MAX) or _SLUG_RE.fullmatch(name) is None:
        raise AppError(
            400,
            "LINK_NAME_INVALID",
            f"A link name has {SLUG_MIN} to {SLUG_MAX} letters, digits or hyphens.",
            details={"min": SLUG_MIN, "max": SLUG_MAX},
        )
    return name


def _is_ended(db: Session, link: PublicLink) -> bool:
    """A link nobody can use any more: revoked, or its share is over."""
    if link.revoked_at is not None:
        return True
    share = link.share or db.get(Share, link.share_id)
    if share is None or share.state not in (ShareState.active, ShareState.pending_approval):
        return True
    return share.expires_at is not None and share.expires_at < utc_now()


def set_slug(db: Session, *, actor: User, share: Share, link: PublicLink, raw: str | None, request=None) -> PublicLink:
    """Give a link a readable address, change it, or (`raw` None or empty) take
    it away. The random address keeps working either way.

    A name leads to one link. One that a LIVE link carries is refused (409
    LINK_NAME_TAKEN); one left on a link that has ended is taken over - "this
    year's price list" under last year's address is what the name is for
    (owner's decision, 2026-12-27). Whoever may create a link may name one: a
    readable address can be guessed, which the form says beside the field, so
    it passes the checks publishing does. Caller commits."""
    if share.created_by_id != actor.id and actor.role != UserRole.admin:
        raise AppError(403, "FORBIDDEN", "Only the share owner or an admin can do that.")
    name = normalize_slug(raw) if raw and raw.strip() else None
    if name == link.slug:
        return link
    if name is not None:
        if not is_allowed_to_create(db, actor):
            raise AppError(403, "PUBLIC_LINK_NOT_ALLOWED", "Your administrator has restricted public links.")
        holder = db.query(PublicLink).filter(PublicLink.slug == name, PublicLink.id != link.id).one_or_none()
        if holder is not None:
            if not _is_ended(db, holder):
                raise AppError(409, "LINK_NAME_TAKEN", "Another link uses this name. Choose a different one.")
            holder.slug = None
            db.flush()
    old = link.slug
    link.slug = name
    db.flush()
    record_audit_event(
        db,
        event_type=AuditEventType.public_link_updated,
        actor_user_id=actor.id,
        target_type="public_link",
        target_id=link.id,
        metadata={"share_id": share.id, "old_name": old, "new_name": name},
        request=request,
    )
    return link


def named_url(db: Session, link: PublicLink) -> str | None:
    """The readable address of a link that has a name."""
    return public_url(db, link.slug) if link.slug else None


def get_link_by_token(db: Session, token: str) -> PublicLink:
    """Look up what stands in a link's address: its random token (by hash), or
    the name its sender gave it. The token first - nothing a sender can type
    may shadow another link's token. Raises 404 PUBLIC_LINK_NOT_FOUND."""
    record = db.query(PublicLink).filter(PublicLink.token_hash == sha256_hex(token)).one_or_none()
    if record is None and len(token) <= SLUG_MAX and _SLUG_RE.fullmatch(token):
        record = db.query(PublicLink).filter(PublicLink.slug == token).one_or_none()
    if record is None:
        raise AppError(404, "PUBLIC_LINK_NOT_FOUND", "Public link not found.")
    return record


def assert_link_usable(db: Session, link: PublicLink, *, allow_exhausted_continuation: bool = False) -> None:
    """Validate link state. Raises if revoked, locked-out, expired share,
    counter exhausted, or share revoked/expired/deleted.

    ``allow_exhausted_continuation`` skips ONLY the exhausted-counter check (a
    Range continuation of the download that consumed the last unit must still
    finish, mirroring the authed path); revoked/locked/expired still apply."""
    if link.revoked_at is not None:
        raise AppError(410, "PUBLIC_LINK_REVOKED", "This public link has been revoked.")
    if link.locked_until is not None and link.locked_until > utc_now():
        raise AppError(
            423,
            "PUBLIC_LINK_LOCKED",
            "This public link is temporarily locked due to repeated failed unlocks.",
        )
    if not allow_exhausted_continuation and link.downloads_remaining is not None and link.downloads_remaining <= 0:
        raise AppError(410, "PUBLIC_LINK_EXHAUSTED", "This public link's download limit has been reached.")
    share = db.query(Share).filter(Share.id == link.share_id).one_or_none()
    if share is None:
        raise AppError(404, "SHARE_NOT_FOUND", "Share for this public link is missing.")
    if share.state != ShareState.active:
        raise AppError(410, "SHARE_NOT_ACTIVE", "The underlying share is no longer active.")
    # NULL expires_at = never-expire (v1.1.4) - skip the time check.
    if share.expires_at is not None and share.expires_at < utc_now():
        raise AppError(410, "SHARE_EXPIRED", "The underlying share has expired.")


# --- Download tickets -------------------------------------------------------
#
# A download through a link is CHARGED, and every mail link scanner (Microsoft
# Safe Links, Proofpoint, Mimecast) renders the page in a mailed link and fetches
# what it points at - so a plain GET can never be what pays. On 2026-11-20 a
# recipient's Microsoft 365 fetched both download buttons of a two-download link
# 44 s after the mail went out: the budget was gone before she saw the mail, and
# the owner was told she had downloaded. The page now POSTs for a ticket on a
# click (`/download-ticket`) and only then navigates to the bytes; the charging
# path refuses a request without a valid one. Secrets were built this way from
# the start (`routers/public_secrets.py`).
#
# Bound to the LINK id (revoke + recreate kills every ticket) and to ONE target,
# a file id or the archive. Lifetime: `downloads.signed_url_ttl_sec`, like `dt`.
# Only a request that would be charged needs one: a corroborated resume and the
# desktop client's `bytes=1-1` probe never pay, so a long download that drops
# after the ticket expired still resumes.
_TICKET_DOMAIN = b"fh:public-download:v1\x00"
ZIP_TARGET = "zip"


def _ticket_sig(link_id: str, target: str, exp: int) -> str:
    return signed_token.sign(f"{link_id}|{target}|{exp}".encode(), domain=_TICKET_DOMAIN)


def issue_download_ticket(link_id: str, target: str, ttl_sec: int) -> str:
    exp = signed_token.now_epoch() + ttl_sec
    return f"{exp}.{_ticket_sig(link_id, target, exp)}"


def assert_download_ticket(ticket: str | None, *, link_id: str, target: str) -> None:
    """403, never 401: nothing here is a wrong secret to retry, and the fix for
    the holder is the page's own Download button."""
    try:
        exp_str, sig = (ticket or "").split(".", 1)
        exp = int(exp_str)
    except ValueError:
        exp, sig = 0, ""
    if exp < signed_token.now_epoch() or not constant_time_equals(_ticket_sig(link_id, target, exp), sig):
        raise AppError(
            403,
            "DOWNLOAD_TICKET_REQUIRED",
            "Open the link and use its Download button.",
        )


def _record_attempt(
    db: Session,
    *,
    link: PublicLink,
    ip: str | None,
    outcome: PublicLinkAttemptOutcome,
) -> None:
    db.add(
        PublicLinkAttempt(
            public_link_id=link.id,
            ip=ip[:_ATTEMPT_IP_MAX] if ip else None,
            outcome=outcome,
        )
    )
    db.flush()


# A single source that fails repeatedly throttles ITSELF (the router returns
# 429) but must NOT be able to set the link-wide lock - otherwise anyone
# holding the URL can DoS the legitimate recipients with ~10 bad guesses
# (audit finding M5). The link-wide lock only escalates when failures span
# several distinct sources - the genuine distributed-brute-force signal.
MIN_DISTINCT_IPS_FOR_LOCK = 3


def _failure_sources(db: Session, link: PublicLink) -> list[str | None]:
    """The source of each failure in the window: an IPv4 address, or the /64 of
    an IPv6 one (`client_ip.source_of`). Counted per address, one /64 rotating
    addresses escaped the per-source 429 and alone supplied the distinct
    sources that lock the link for every recipient. The per-source cap and the
    lock keep the window small, so the fold runs here."""
    window_sec = settings_registry.effective(db, settings_registry.K.PUBLIC_LINK_PASSWORD_WINDOW_SEC)
    cutoff = utc_now() - timedelta(seconds=window_sec)
    rows = db.query(PublicLinkAttempt.ip).filter(
        PublicLinkAttempt.public_link_id == link.id,
        PublicLinkAttempt.outcome == PublicLinkAttemptOutcome.failure,
        PublicLinkAttempt.attempted_at >= cutoff,
    )
    return [source_of(ip) if ip else None for (ip,) in rows]


def ip_is_rate_limited(db: Session, link: PublicLink, ip: str | None) -> bool:
    """True when THIS ip's source has hit the per-source failure cap in the
    window. The unlock router refuses it (429) without locking out others."""
    if ip is None:
        return False
    source = source_of(ip)
    return sum(s == source for s in _failure_sources(db, link)) >= settings_registry.effective(
        db, settings_registry.K.PUBLIC_LINK_PASSWORD_RATE_LIMIT
    )


def verify_password(
    db: Session,
    *,
    link: PublicLink,
    password: str,
    ip: str | None,
) -> bool:
    """Returns True on match. On miss, records the attempt and may set
    `locked_until` if the failure count crosses the threshold."""
    if link.password_hash is None:
        # No password set - treat any unlock attempt as immediate success.
        # (Caller shouldn't be asking, but be permissive.)
        return True

    if not password:
        # Empty password → fast fail. (Was hmac.compare_digest("", password),
        # which raises TypeError on any non-ASCII password - a German/Unicode
        # password like "Schlüssel" 500'd here before argon2_verify, silently
        # bricking the link for every recipient and flooding the error log
        # un-rate-limited. argon2_verify below is constant-time + Unicode-safe.)
        _record_attempt(db, link=link, ip=ip, outcome=PublicLinkAttemptOutcome.failure)
        return False

    ok = argon2_verify(link.password_hash, password)
    outcome = PublicLinkAttemptOutcome.success if ok else PublicLinkAttemptOutcome.failure
    _record_attempt(db, link=link, ip=ip, outcome=outcome)
    if ok:
        return True

    sources = _failure_sources(db, link)
    failures, distinct_sources = len(sources), len(set(sources))
    # Link-wide lock ONLY for a distributed attack (many sources). A single
    # noisy source is handled by the router's per-source rate-limit check.
    if (
        failures >= settings_registry.effective(db, settings_registry.K.PUBLIC_LINK_PASSWORD_RATE_LIMIT)
        and distinct_sources >= MIN_DISTINCT_IPS_FOR_LOCK
    ):
        link.locked_until = utc_now() + timedelta(
            seconds=settings_registry.effective(db, settings_registry.K.PUBLIC_LINK_LOCKOUT_SEC)
        )
        _record_attempt(db, link=link, ip=ip, outcome=PublicLinkAttemptOutcome.locked)
        logger.warning(
            "public_link %s locked: %d failures from %d distinct sources in %ds window",
            link.id,
            failures,
            distinct_sources,
            settings_registry.effective(db, settings_registry.K.PUBLIC_LINK_PASSWORD_WINDOW_SEC),
        )
    return False


def decrement_counter(db: Session, *, link: PublicLink) -> tuple[bool, int | None]:
    """Atomically decrement downloads_remaining iff > 0.

    Returns ``(allowed, new_remaining)``:
    - ``allowed`` is True when the download is permitted.
    - ``new_remaining`` is the post-decrement value, or ``None`` for
      unlimited links. The session-level ``link`` is refreshed on a
      successful decrement so callers reading ``link.downloads_remaining``
      see the post-update value (used by ``notify_owner_on_download`` to
      report the correct count to the share owner).
    """
    # Every charged download is counted, limit or none: an unlimited link (the
    # usual newsletter link) had no number its owner could read.
    if link.downloads_remaining is None:
        db.execute(
            update(PublicLink).where(PublicLink.id == link.id).values(download_count=PublicLink.download_count + 1)
        )
        db.flush()
        return True, None
    stmt = (
        update(PublicLink)
        .where(
            PublicLink.id == link.id,
            PublicLink.downloads_remaining > 0,
        )
        .values(
            downloads_remaining=PublicLink.downloads_remaining - 1,
            download_count=PublicLink.download_count + 1,
        )
    )
    result = db.execute(stmt)
    db.flush()
    if updated_rows(result) == 0:
        return False, link.downloads_remaining
    db.refresh(link)
    return True, link.downloads_remaining


def update_limit(
    db: Session,
    *,
    actor: User,
    share: Share,
    link: PublicLink,
    new_limit: int | None,
    clear: bool,
    request=None,
) -> PublicLink:
    """Change a live link's download limit; the URL stays the same.

    Before this the only way to give a link more downloads was revoke and
    recreate - a NEW URL, which killed the one already mailed (2026-11-20: the
    recipient's mail scanner had spent it). Same semantics as
    `share.update_share_limit`: `clear` makes it unlimited; `new_limit=N` keeps
    the used count (old limit - old remaining, 0 when it was unlimited) and
    leaves max(0, N - used), so raising a spent link opens it again and lowering
    below what was used leaves 0. Raising or removing the limit publishes the
    link to more downloads, so it passes the checks creating one does; lowering
    never needs them. Caller commits."""
    if share.created_by_id != actor.id and actor.role != UserRole.admin:
        raise AppError(403, "FORBIDDEN", "Only the share owner or an admin can do that.")
    if new_limit is not None and new_limit <= 0:
        raise AppError(400, "INVALID_DOWNLOAD_LIMIT", "download_limit must be a positive integer.")
    if share.state not in (ShareState.active, ShareState.pending_approval):
        raise AppError(409, "SHARE_NOT_ACTIVE", "Only an active share's link can be changed.")
    # Locked: a download decrementing between this read and the write below
    # would otherwise be handed back.
    db.refresh(link, with_for_update=True)
    old_limit, old_remaining = link.download_limit, link.downloads_remaining
    if clear:
        if old_limit is None and old_remaining is None:
            return link
        limit, remaining = None, None
    elif new_limit is None:
        return link
    else:
        used = old_limit - old_remaining if old_limit is not None and old_remaining is not None else 0
        limit, remaining = new_limit, max(0, new_limit - used)

    widening = old_remaining is not None and (remaining is None or remaining > old_remaining)
    if widening and actor.role != UserRole.admin:
        if share.state == ShareState.pending_approval:
            raise AppError(
                409,
                "APPROVAL_REQUIRED",
                "Only an admin can raise or remove the limit while the share awaits approval.",
            )
        _assert_publishing_needs_no_review(db, share, actor, widening=True)
        if not is_allowed_to_create(db, actor):
            raise AppError(
                403,
                "PUBLIC_LINK_NOT_ALLOWED",
                "Your administrator has restricted public links.",
            )

    link.download_limit, link.downloads_remaining = limit, remaining
    db.flush()
    record_audit_event(
        db,
        event_type=AuditEventType.public_link_updated,
        actor_user_id=actor.id,
        target_type="public_link",
        target_id=link.id,
        metadata={
            "share_id": share.id,
            "old_limit": old_limit,
            "old_remaining": old_remaining,
            "new_limit": limit,
            "new_remaining": remaining,
            "cleared": clear,
        },
        request=request,
    )
    return link


def revoke(db: Session, *, actor: User, link: PublicLink, request=None) -> None:
    if link.revoked_at is not None:
        return  # idempotent
    # The SHARE's owner, like every other link route: on an approved share only
    # an admin may attach a link, and its creator then kept it from the owner.
    if link.share.created_by_id != actor.id and actor.role != UserRole.admin:
        raise AppError(403, "FORBIDDEN", "Only the share owner or an admin can do that.")
    link.revoked_at = utc_now()
    db.flush()
    record_audit_event(
        db,
        event_type=AuditEventType.public_link_revoked,
        actor_user_id=actor.id,
        target_type="public_link",
        target_id=link.id,
        request=request,
    )


def record_consumption(db: Session, *, link: PublicLink, file_id: str | None, ip: str | None, request=None) -> None:
    """Audit row for a successful download. Caller has already done the
    counter decrement and DownloadLog insert. `file_id` is None for a bulk-ZIP
    download (no single file)."""
    record_audit_event(
        db,
        event_type=AuditEventType.public_link_consumed,
        actor_user_id=None,
        target_type="public_link",
        target_id=link.id,
        metadata={"file_id": file_id, "ip": ip, "share_id": link.share_id},
        request=request,
    )


def _notify_owner(
    db: Session,
    link: PublicLink,
    *,
    filename: str | None = None,
    archive_files: int | None = None,
    size_bytes: int,
    downloads_remaining: int | None,
) -> None:
    """The one `public_link_downloaded` dispatch both notify paths send; they
    differ only in what the payload names (audit 2026-11-08): one file's name,
    or for the archive how many files it held - worded per reader, "3 files
    (ZIP)" stood in the German mail and bell as it was."""
    if not link.notify_on_download:
        return
    share = db.query(Share).filter(Share.id == link.share_id).one()
    # The share's owner, not the link's creator: an admin may attach the link.
    owner = db.query(User).filter(User.id == share.created_by_id).one_or_none()
    if owner is None or owner.is_disabled:
        return
    share_url = f"{site_svc.get_site_url(db)}/share/{share.id}"
    payload = {
        "owner_name": owner.display_name,
        "subject": share.subject,
        "filename": filename,
        "size_bytes": size_bytes,
        "at": utc_now(),
        "downloads_remaining": downloads_remaining,
        "share_url": share_url,
    }
    if archive_files is not None:
        phrases.say(payload, "filename", "files_zip", n=archive_files)
    notif_svc.dispatch(
        db,
        user=owner,
        category=NotificationCategory.public_link_downloaded,
        payload=payload,
        link_url=share_url,
        email_to=owner.email,
    )


def notify_owner_on_download(
    db: Session,
    *,
    link: PublicLink,
    file: File,
    downloads_remaining: int | None,
) -> None:
    """Dispatch the public_link_downloaded notification to the share's owner.

    No-op when the link's notify_on_download flag is unset, or the owner
    is missing/disabled. Caller passes the post-decrement counter so the
    payload reports the count the recipient actually has left, not the
    pre-decrement value off by one (the in-memory ``link`` is refreshed
    by ``decrement_counter`` on success, but routes that pass NULL-limit
    links never see a refresh - explicit param keeps both paths honest)."""
    _notify_owner(
        db,
        link,
        filename=file.original_filename,
        size_bytes=file.size_bytes,
        downloads_remaining=downloads_remaining,
    )


def notify_owner_on_archive_download(
    db: Session,
    *,
    link: PublicLink,
    file_count: int,
    total_bytes: int,
    downloads_remaining: int | None,
) -> None:
    """Bulk-ZIP variant of `notify_owner_on_download`. A ZIP names no single
    file, so the payload reports a synthetic '<n> files (ZIP)' label + the
    combined size instead of one filename - never leak the file list."""
    _notify_owner(
        db,
        link,
        archive_files=file_count,
        size_bytes=total_bytes,
        downloads_remaining=downloads_remaining,
    )


# ---------------------------------------------------------------------------
# Policy gate (post-Phase 10) - shared logic lives in services/policy_gate.
# ---------------------------------------------------------------------------


def _policy_keys() -> dict[str, str]:
    from . import settings as settings_svc

    return {
        "mode_key": settings_svc.Keys.PUBLIC_LINK_POLICY_MODE,
        "users_key": settings_svc.Keys.PUBLIC_LINK_ALLOWED_USERS,
        "groups_key": settings_svc.Keys.PUBLIC_LINK_ALLOWED_GROUPS,
    }


def resolve_policy(db: Session) -> tuple[str, list[int], list[int]]:
    from . import policy_gate

    return policy_gate.resolve_policy(db, **_policy_keys())


def is_allowed_to_create(db: Session, user: User) -> bool:
    """True if `user` may create a public link under the active policy.
    Admin always passes (operator escape hatch)."""
    from . import policy_gate

    return policy_gate.is_allowed(db, user, **_policy_keys())
