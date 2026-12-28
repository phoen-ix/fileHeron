"""/api/admin/users + /api/admin/erasure-receipts."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from ... import languages
from ...dependencies import get_current_admin, get_db
from ...middleware.errors import AppError
from ...models.audit_log import AuditEventType, AuditLog
from ...models.file import FileState
from ...models.user import User, UserRole
from ...models.user_totp import UserTOTP
from ...schemas.account import CancelEmailChangeResponse
from ...schemas.admin import (
    AdminChangeEmailRequest,
    AdminChangeEmailResponse,
    AdminUserItem,
    AdminUserListResponse,
    CreateUserRequest,
    EndSharesResponse,
    ErasePreflightResponse,
    EraseUserRequest,
    EraseUserResponse,
    ForcePasswordResetResponse,
    LiveShareItem,
    LiveSharesResponse,
    UpdateUserRequest,
)
from ...services import email_change as email_change_svc
from ...services import erasure as erasure_svc
from ...services import file as file_svc
from ...services import share as share_svc
from ...services import site as site_svc
from ...services import step_up
from ...services import user_management as um_svc

router = APIRouter()


def _locked_until(u: User):
    """`locked_until` only while it is in force - a lapsed lockout leaves the
    column set until the next login attempt, and the page must not call that
    account locked."""
    from ...services import rate_limit as rate_limit_svc

    return u.locked_until if rate_limit_svc.is_account_locked(u) else None


def _to_user_item(db: Session, u: User) -> AdminUserItem:
    """Single-user serialization (detail / invite responses). The list
    endpoint uses `_hydrate_user_items` for bulk efficiency."""
    from ...services import quota as quota_svc
    from ...services import twofa_policy as twofa_policy_svc

    return AdminUserItem(
        id=u.id,
        display_name=u.display_name,
        email=u.email,
        role=u.role,
        is_disabled=u.is_disabled,
        requires_2fa=twofa_policy_svc.is_2fa_required(db, u),
        quota_bytes=u.quota_bytes,
        storage_used_bytes=quota_svc.storage_used_bytes(db, user_id=u.id),
        created_at=u.created_at,
        last_login_at=u.last_login_at,
        # TOTP, or a passkey while passkey sign-in counts it - the same rule
        # the requirement above is satisfied by.
        has_2fa=twofa_policy_svc.has_second_factor(db, u),
        email_verified=u.email_verified,
        locked_until=_locked_until(u),
    )


def _hydrate_user_items(db: Session, rows: list[User]) -> list[AdminUserItem]:
    """Serialize a page of users with bulk lookups - one TOTP query, one
    policy resolve (+ at most one group query), one Redis MGET for quota -
    instead of the old ~3 round-trips per row."""
    from ...services import quota as quota_svc
    from ...services import twofa_policy as twofa_policy_svc

    if not rows:
        return []
    ids = [u.id for u in rows]
    totp_enabled: dict[int, bool] = {
        t.user_id: t.enabled_at is not None for t in db.query(UserTOTP).filter(UserTOTP.user_id.in_(ids)).all()
    }
    requires_2fa = twofa_policy_svc.is_2fa_required_bulk(db, rows)
    passkey_2fa = twofa_policy_svc.passkey_holders(db, ids)
    used = quota_svc.storage_used_bytes_bulk(db, ids)
    return [
        AdminUserItem(
            id=u.id,
            display_name=u.display_name,
            email=u.email,
            role=u.role,
            is_disabled=u.is_disabled,
            requires_2fa=requires_2fa.get(u.id, False),
            quota_bytes=u.quota_bytes,
            storage_used_bytes=used.get(u.id, 0),
            created_at=u.created_at,
            last_login_at=u.last_login_at,
            has_2fa=totp_enabled.get(u.id, False) or u.id in passkey_2fa,
            email_verified=u.email_verified,
            locked_until=_locked_until(u),
        )
        for u in rows
    ]


@router.get("/users", response_model=AdminUserListResponse)
def list_users(
    q: str = Query("", max_length=120),
    role: UserRole | None = Query(None),
    page: int = Query(1, ge=1, le=1000),
    page_size: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> AdminUserListResponse:
    rows, total = um_svc.list_users(db, q=q, role=role, page=page, page_size=page_size)
    return AdminUserListResponse(
        items=_hydrate_user_items(db, rows),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/users", response_model=AdminUserItem, status_code=status.HTTP_201_CREATED)
async def create_user(
    payload: CreateUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> AdminUserItem:
    """Create a user immediately - no invite email, email pre-verified, with
    an admin-set password. The 'skip invite' path of the admin invite form."""
    user = await um_svc.create_user_as_admin(
        db,
        actor=admin,
        email=str(payload.email),
        display_name=payload.display_name,
        password=payload.password,
        target_role=payload.target_role,
        initial_group_ids=payload.initial_group_ids,
        request=request,
    )
    db.commit()
    return _to_user_item(db, user)


@router.get("/users/{user_id}", response_model=AdminUserItem)
def get_user(
    user_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> AdminUserItem:
    return _to_user_item(db, um_svc.get_or_404(db, user_id))


@router.patch("/users/{user_id}", response_model=AdminUserItem)
def update_user(
    user_id: int,
    payload: UpdateUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> AdminUserItem:
    target = um_svc.get_or_404(db, user_id)
    if target.id == admin.id and payload.is_disabled is True:
        raise AppError(400, "CANNOT_DISABLE_SELF", "An admin cannot disable themselves.")
    quota = payload.quota_bytes
    if quota is None and "quota_bytes" in payload.model_fields_set:
        # An explicit null is the SPA's blank quota field - "unlimited", which
        # the service spells 0. Its None means "not part of this edit".
        quota = 0
    um_svc.update_user(
        db,
        actor=admin,
        target=target,
        display_name=payload.display_name,
        role=payload.role,
        quota_bytes=quota,
        is_disabled=payload.is_disabled,
        request=request,
    )
    db.commit()
    return _to_user_item(db, target)


@router.post(
    "/users/{user_id}/force-password-reset",
    response_model=ForcePasswordResetResponse,
)
def force_password_reset(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> ForcePasswordResetResponse:
    target = um_svc.get_or_404(db, user_id)
    forced = um_svc.force_password_reset(db, actor=admin, target=target, request=request)
    db.commit()
    from ...services import email as email_svc
    from ...services import site as site_svc

    return ForcePasswordResetResponse(
        plaintext_token=forced.token,
        reset_url=email_svc.password_reset_url(site_svc.get_site_url(db), forced.token),
        expires_at=forced.expires_at,
    )


# How many of a person's live shares the page lists; the totals count all.
_LIVE_SHARES_SHOWN = 100


@router.get("/users/{user_id}/live-shares", response_model=LiveSharesResponse)
def live_shares(
    user_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> LiveSharesResponse:
    """What this person has sent that is still out, and which of it hangs on a
    public link. Disabling an account leaves all of it in place - clients keep
    what they were sent - so this is where the admin sees what a leaver left."""
    from ..shares import _effective_subject

    target = um_svc.get_or_404(db, user_id)
    rows, total, with_link = share_svc.live_shares_of(db, target.id, limit=_LIVE_SHARES_SHOWN)
    return LiveSharesResponse(
        items=[
            LiveShareItem(
                id=s.id,
                subject=_effective_subject(s, list(s.files)),
                kind=s.kind.value,
                created_at=s.created_at,
                expires_at=s.expires_at,
                file_count=sum(1 for f in s.files if f.state != FileState.deleted),
                has_public_link=has_link,
            )
            for s, has_link in rows
        ],
        total=total,
        with_public_link=with_link,
    )


@router.post("/users/{user_id}/end-shares", response_model=EndSharesResponse)
def end_shares(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> EndSharesResponse:
    """End everything this person has out, in one step: each active share is
    expired as the admin could expire it one by one (its files are deleted and
    its public link stops), each with its own audit row. Committed per share,
    so one failure does not undo the rest."""
    target = um_svc.get_or_404(db, user_id)
    ended = failed = 0
    for sid in share_svc.live_share_ids_of(db, target.id):
        try:
            share = share_svc.get_share_or_404(db, sid)
            _, to_purge = share_svc.expire_share_now(db, user=admin, share=share, request=request)
            db.commit()
            file_svc.purge_expired_bytes(db, to_purge, reason="admin_end_all")
            ended += 1
        except AppError:
            # Ended by someone else in the meantime: nothing left to do for it.
            db.rollback()
            failed += 1
    return EndSharesResponse(ended=ended, failed=failed)


@router.post("/users/{user_id}/unlock", response_model=AdminUserItem)
def unlock_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> AdminUserItem:
    """Lift a login lockout now. No password re-entry, like force-reset: it
    grants nothing the user's own next successful login would not."""
    target = um_svc.get_or_404(db, user_id)
    um_svc.unlock_account(db, actor=admin, target=target, request=request)
    db.commit()
    return _to_user_item(db, target)


@router.post("/users/{user_id}/email", response_model=AdminChangeEmailResponse)
async def change_user_email(
    user_id: int,
    payload: AdminChangeEmailRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> AdminChangeEmailResponse:
    """Change a user's email (the admin's own included). Follows the
    configured verification mode unless `skip_verification` is set, and resets
    the SSO binding per the configured OIDC mode when the user is bound."""
    target = um_svc.get_or_404(db, user_id)
    outcome = email_change_svc.request_email_change(
        db,
        target=target,
        new_email=str(payload.new_email),
        initiated_by=admin,
        request=request,
        skip_verification=payload.skip_verification,
    )
    db.commit()
    await email_change_svc.dispatch_request_emails(db, outcome)

    confirm_url = old_confirm_url = None
    if not outcome.applied and outcome.new_token:  # a pending change always mints one
        from ...services import email as email_svc
        from ...services import site as site_svc

        base = site_svc.get_site_url(db)
        confirm_url = email_svc.confirm_email_change_url(base, outcome.new_token)
        if outcome.old_token:
            old_confirm_url = email_svc.confirm_email_change_url(base, outcome.old_token)
    db.refresh(target)
    return AdminChangeEmailResponse(
        applied=outcome.applied,
        mode=outcome.mode,
        oidc_reset=outcome.oidc_reset,
        set_password_token_issued=outcome.set_password_token is not None,
        confirm_url=confirm_url,
        old_confirm_url=old_confirm_url,
        user=_to_user_item(db, target),
    )


@router.delete("/users/{user_id}/email", response_model=CancelEmailChangeResponse, status_code=200)
def cancel_user_email_change(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> dict:
    """Withdraw a user's pending email change(s).

    The service branch this calls has existed since the feature shipped,
    documented as "self/admin revoke", with nothing calling it - so an admin who
    started a change to a mistyped address could only wait 24h for the token to
    expire (audit 2026-07-30, flow-emailchange-8)."""
    target = um_svc.get_or_404(db, user_id)
    count = email_change_svc.cancel_email_change(db, user=target, actor=admin, request=request)
    db.commit()
    return {"ok": True, "cancelled": count}


@router.get("/users/{user_id}/erase/preflight", response_model=ErasePreflightResponse)
def erase_preflight(
    user_id: int,
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_admin),
) -> dict:
    """Pre-flight summary so the admin's confirm dialog can show
    'about to delete N files (M bytes) and anonymize K share recipient
    references' before they hit the irreversible erase button."""
    target = um_svc.get_or_404(db, user_id)
    return erasure_svc.compute_erasure_summary(db, target=target)


@router.get("/erasure-receipts/{audit_id}/pdf")
def erasure_receipt_pdf(
    audit_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> Response:
    """Generate a verifiable PDF receipt of a past erasure. The admin
    UI offers a download button after a successful erasure, but any
    admin can re-pull a past one given the audit row id."""
    row = (
        db.query(AuditLog)
        .filter(
            AuditLog.id == audit_id,
            AuditLog.event_type == AuditEventType.user_erased.value,
        )
        .one_or_none()
    )
    if row is None:
        raise AppError(404, "ERASURE_AUDIT_NOT_FOUND", "No erasure audit event with that id.")
    pdf_bytes = erasure_svc.generate_receipt_pdf(
        row, locale=languages.code_of(admin.locale), app_name=site_svc.get_app_name(db)
    )
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="erasure-receipt-{audit_id}.pdf"'},
    )


@router.post(
    "/users/{user_id}/erase",
    response_model=EraseUserResponse,
    status_code=status.HTTP_200_OK,
)
def erase_user(
    user_id: int,
    payload: EraseUserRequest,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
) -> EraseUserResponse:
    step_up.verify_password_or_403(db, admin, payload.password, request=request)
    target = um_svc.get_or_404(db, user_id)
    summary = erasure_svc.erase_user(db, actor=admin, target=target, request=request)
    db.commit()
    return EraseUserResponse(**summary)
