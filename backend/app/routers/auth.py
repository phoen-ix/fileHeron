"""/api/auth/* endpoints.

The refresh token lives in an httpOnly cookie scoped to /api/auth so it is
NEVER attached to other API routes (uploads, downloads, etc.).
"""

from __future__ import annotations

import logging

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Cookie,
    Depends,
    Request,
    Response,
    status,
)
from sqlalchemy.orm import Session

from ..config import settings
from ..dependencies import get_current_user, get_db
from ..middleware.errors import AppError
from ..models.audit_log import AuditEventType
from ..models.refresh_token import RefreshToken
from ..models.user import User
from ..schemas.auth import (
    CancelEmailChangeRequest,
    CompleteSecondFactorRequest,
    ConfirmEmailChangeRequest,
    ConfirmEmailChangeResponse,
    ForgotPasswordRequest,
    LoginRecoveryRequest,
    LoginRequest,
    LoginResponse,
    RefreshResponse,
    RegisterFromInviteRequest,
    ResendVerificationResponse,
    ResetPasswordRequest,
    VerifyEmailRequest,
)
from ..schemas.common import OkResponse, RevokedCountResponse
from ..schemas.two_factor import SessionListResponse, SessionResponse
from ..services import auth as auth_svc
from ..services import email as email_svc
from ..services import email_change as email_change_svc
from ..services import jwt_session, settings_registry
from ..services import rate_limit as rate_limit_svc
from ..services.audit import record_audit_event
from ..utils.client_ip import get_client_ip
from ..utils.crypto import refresh_token_hash
from ..utils.timeutil import utc_now

router = APIRouter(prefix="/api/auth", tags=["auth"])
logger = logging.getLogger("fileheron.routers.auth")

# The refresh-cookie policy lives in services/jwt_session.py (one copy for the
# five routers that set it).
_set_refresh_cookie = jwt_session.set_refresh_cookie
_clear_refresh_cookie = jwt_session.clear_refresh_cookie


@router.post("/register-from-invite", status_code=status.HTTP_200_OK, response_model=LoginResponse)
async def register_from_invite(
    payload: RegisterFromInviteRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "register", ip, settings_registry.effective(db, settings_registry.K.RATE_LIMIT_REGISTER)
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")
    user = await auth_svc.register_from_invite(
        db,
        plaintext_token=payload.token,
        password=payload.password,
        display_name=payload.display_name,
        locale=payload.locale,
        request=request,
    )
    # Issue session immediately so the new user is logged in. Through the same
    # funnel as every other login flow: minting the tokens inline skipped the
    # known_devices upsert, so the browser that just registered was still
    # unknown and the user's FIRST real sign-in - same machine, minutes later -
    # fired a "new device" security alert about itself. The alert is suppressed
    # here only because consuming the invite is already proof of control.
    access, expires_in, refresh_plain = auth_svc.finalize_successful_login(
        db,
        user=user,
        request=request,
        settings=settings,
        via="register_from_invite",
        email_value=user.email,
        notify_new_device=False,
    )
    rate_limit_svc.record_success(db, user=user)
    db.commit()
    _set_refresh_cookie(response, refresh_plain, db)
    return LoginResponse(access_token=access, expires_in_seconds=expires_in)


@router.post("/login", status_code=status.HTTP_200_OK, response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    _user, access, expires_in, refresh_plain = await auth_svc.login(
        db,
        email=payload.email,
        password=payload.password,
        totp_code=payload.totp_code,
        request=request,
        settings=settings,
    )
    db.commit()
    _set_refresh_cookie(response, refresh_plain, db)
    return LoginResponse(access_token=access, expires_in_seconds=expires_in)


@router.post("/login/recovery", status_code=status.HTTP_200_OK, response_model=LoginResponse)
async def login_recovery(
    payload: LoginRecoveryRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """Login using a recovery code instead of a TOTP code. The recovery code
    is consumed (one-time use)."""
    _user, access, expires_in, refresh_plain = await auth_svc.login_with_recovery(
        db,
        email=payload.email,
        password=payload.password,
        recovery_code=payload.recovery_code,
        request=request,
        settings=settings,
    )
    db.commit()
    _set_refresh_cookie(response, refresh_plain, db)
    return LoginResponse(access_token=access, expires_in_seconds=expires_in)


@router.post("/2fa/complete", status_code=status.HTTP_200_OK, response_model=LoginResponse)
async def complete_second_factor(
    payload: CompleteSecondFactorRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> LoginResponse:
    """Finish a login that presented its first factor via OIDC or a passkey.

    Neither of those paths challenged an enrolled TOTP factor - both went
    straight to finalize_successful_login - so switching 2FA on did nothing for
    anyone who signed in that way, silently. This is where the second factor is
    actually demanded.

    Throttled per-IP as well as by the account lockout the service applies:
    the pending token names its own subject, so without an IP budget an
    attacker holding one leaked token could grind TOTP codes at line rate.
    """
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "twofa_complete",
        ip,
        settings_registry.effective(db, settings_registry.K.RATE_LIMIT_LOGIN),
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")

    _user, access, expires_in, refresh_plain = await auth_svc.complete_pending_second_factor(
        db,
        pending_token=payload.pending_token,
        totp_code=payload.totp_code,
        recovery_code=payload.recovery_code,
        request=request,
        settings=settings,
    )
    db.commit()
    _set_refresh_cookie(response, refresh_plain, db)
    return LoginResponse(access_token=access, expires_in_seconds=expires_in)


@router.post("/refresh", status_code=status.HTTP_200_OK, response_model=RefreshResponse)
def refresh(
    request: Request,
    response: Response,
    fh_refresh: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> RefreshResponse:
    if not fh_refresh:
        # Not an error worth a row: the SPA asks for a refresh on every page
        # load, so this is every signed-out visitor - and every mail link
        # scanner rendering a mailed page, twice each. 44 of the reference
        # host's 241 error-log rows were this line (2026-11-29).
        raise AppError(401, "AUTH_REQUIRED", "Refresh cookie missing.", capture=False)
    _user, access, expires_in, new_refresh_plain = jwt_session.rotate_refresh(
        db, refresh_token_plain=fh_refresh, request=request, settings=settings
    )
    db.commit()
    _set_refresh_cookie(response, new_refresh_plain, db)
    return RefreshResponse(access_token=access, expires_in_seconds=expires_in)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    fh_refresh: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> Response:
    if fh_refresh:
        jwt_session.logout(db, refresh_token_plain=fh_refresh, request=request)
        db.commit()
    _clear_refresh_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


async def _send_password_reset_detached(
    *,
    to: str,
    locale,
    display_name: str,
    token: str,
    app_url: str,
    site_timezone: str,
) -> None:
    """Runs after the response is on the wire, so the request-scoped session is
    already closed and this opens its own. A send failure must not escape: the
    caller has already been answered 200, and the mail log records the failure
    either way."""
    from ..database import SessionLocal

    db = SessionLocal()
    try:
        await email_svc.send_password_reset_email(
            to=to,
            locale=locale,
            display_name=display_name,
            token=token,
            app_url=app_url,
            site_timezone=site_timezone,
            db=db,
        )
    except Exception:
        logger.warning("password-reset email send failed", exc_info=True)
    finally:
        db.close()


@router.post("/forgot-password", response_model=OkResponse, status_code=status.HTTP_200_OK)
async def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
) -> dict:
    """Always returns 200 - never reveals whether the email exists."""
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "forgot", ip, settings_registry.effective(db, settings_registry.K.RATE_LIMIT_REGISTER)
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")
    result = auth_svc.begin_password_reset(db, email=payload.email, request=request)
    db.commit()
    if result is not None:
        user, plaintext = result
        from ..services import site as site_svc

        # Hand the send to a background task rather than awaiting it here.
        #
        # The docstring above promises this never reveals whether the address
        # exists, and the body is identical either way - but the LATENCY was
        # not. The unknown-address branch returned immediately while the
        # known-address branch first paid a full SMTP connect, TLS handshake and
        # DATA round-trip, routinely hundreds of milliseconds. That is a
        # trivially measurable account-existence oracle on an endpoint whose
        # entire purpose is not to be one, and this codebase already maintains
        # a _DUMMY_PASSWORD_HASH on the login path for precisely the same
        # reason (audit 2026-07-30).
        # To the STORED address. `payload.email` is what the caller typed, and
        # a lookup that matched it is not proof they are the same address: under
        # the old accent-insensitive collation `kevin@exämple.com` found
        # `kevin@example.com`, and the reset link went to the lookalike domain.
        background.add_task(
            _send_password_reset_detached,
            to=user.email,
            locale=user.locale,
            display_name=user.display_name,
            token=plaintext,
            app_url=site_svc.get_site_url(db),
            site_timezone=site_svc.get_site_timezone(db),
        )
    return {"ok": True}


@router.post("/reset-password", response_model=OkResponse, status_code=status.HTTP_200_OK)
async def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "reset", ip, settings_registry.effective(db, settings_registry.K.RATE_LIMIT_REGISTER)
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")
    await auth_svc.consume_password_reset(
        db, plaintext_token=payload.token, new_password=payload.new_password, request=request
    )
    db.commit()
    # Force re-login: clear refresh cookie if present.
    _clear_refresh_cookie(response)
    return {"ok": True}


@router.post("/verify-email", response_model=OkResponse, status_code=status.HTTP_200_OK)
def verify_email(payload: VerifyEmailRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "verify", ip, settings_registry.effective(db, settings_registry.K.RATE_LIMIT_REGISTER)
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")
    auth_svc.consume_email_verification(db, plaintext_token=payload.token, request=request)
    db.commit()
    return {"ok": True}


@router.post("/confirm-email-change", response_model=ConfirmEmailChangeResponse, status_code=status.HTTP_200_OK)
async def confirm_email_change(
    payload: ConfirmEmailChangeRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict:
    """Public confirm of a pending email change (the token is the auth). In
    verify_both mode this confirms one side; the change applies only once both
    sides have confirmed. On apply, the user's sessions are revoked, so clear
    the refresh cookie to force a fresh sign-in with the new identity."""
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "verify", ip, settings_registry.effective(db, settings_registry.K.RATE_LIMIT_REGISTER)
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")
    outcome = email_change_svc.confirm_email_change(db, token=payload.token, request=request)
    db.commit()
    if outcome.applied:
        _clear_refresh_cookie(response)
        await email_change_svc.dispatch_confirm_emails(db, outcome)
    return {
        "ok": True,
        "applied": outcome.applied,
        "pending_side": outcome.pending_side,
        "oidc_reset": outcome.oidc_reset,
        "set_password_required": outcome.set_password_token is not None,
    }


@router.post("/cancel-email-change", response_model=OkResponse, status_code=status.HTTP_200_OK)
def cancel_email_change(
    payload: CancelEmailChangeRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    """Old-address 'it wasn't me' kill switch for a pending email change."""
    ip = get_client_ip(request) or ""
    if not rate_limit_svc.check_ip_allowed(
        "verify", ip, settings_registry.effective(db, settings_registry.K.RATE_LIMIT_REGISTER)
    ):
        raise AppError(429, "RATE_LIMITED", "Too many attempts; try again shortly.")
    email_change_svc.cancel_email_change(db, token=payload.token, request=request)
    db.commit()
    return {"ok": True}


@router.post("/resend-verification", response_model=ResendVerificationResponse, status_code=status.HTTP_200_OK)
async def resend_verification(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    if user.email_verified:
        return {"ok": True, "already_verified": True}
    plaintext = auth_svc.begin_email_verification(db, user=user)
    db.commit()
    # The send used to be a TODO: the token was minted, committed, stashed on
    # request.state and never delivered, so "resend" returned 200 and did
    # nothing (audit 2026-07-30). Everything else for this mail already existed
    # - template, subject, placeholder spec, mail-log masking - only the sender
    # was missing.
    from ..services import site as site_svc

    await email_svc.send_verification_email(
        to=user.email,
        locale=user.locale,
        display_name=user.display_name,
        token=plaintext,
        app_url=site_svc.get_site_url(db),
        site_timezone=site_svc.get_site_timezone(db),
        db=db,
    )
    return {"ok": True}


# ---------------------------------------------------------------------------
# Active sessions. These live under /api/auth (not /api/account) so the
# refresh cookie - which is path-scoped to /api/auth - is sent, letting us
# flag the current session and keep it on "sign out others".
# ---------------------------------------------------------------------------


@router.get("/sessions", response_model=SessionListResponse)
def list_sessions(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    fh_refresh: str | None = Cookie(default=None),
) -> SessionListResponse:
    current_hash = refresh_token_hash(fh_refresh) if fh_refresh else None
    # Active = not revoked AND not yet past TTL. Without the second clause
    # expired-but-not-yet-swept tokens would show as "active" for days.
    rows = (
        db.query(RefreshToken)
        .filter(
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > utc_now(),
        )
        .order_by(RefreshToken.created_at.desc(), RefreshToken.id.desc())
        .all()
    )
    return SessionListResponse(
        items=[
            SessionResponse(
                id=row.id,
                created_at=row.created_at,
                last_used_at=row.last_used_at,
                expires_at=row.expires_at,
                created_ip=row.created_ip,
                created_ua=row.created_ua,
                is_current=(row.token_hash == current_hash),
            )
            for row in rows
        ]
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(
    session_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    """Audited like the admin's revoke: a user who spotted a stolen session and
    ended it left the investigating admin no row saying when or from where."""
    row = db.query(RefreshToken).filter(RefreshToken.id == session_id, RefreshToken.user_id == user.id).one_or_none()
    if row is None:
        raise AppError(404, "SESSION_NOT_FOUND", "Session not found.")
    if row.revoked_at is None:
        row.revoked_at = utc_now()
        record_audit_event(
            db,
            event_type=AuditEventType.refresh_token_self_revoked,
            actor_user_id=user.id,
            target_type="refresh_token",
            target_id=row.id,
            metadata={"reason": "self_revoked"},
            request=request,
        )
    db.commit()


@router.post("/sessions/revoke-others", response_model=RevokedCountResponse)
def revoke_other_sessions(
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    fh_refresh: str | None = Cookie(default=None),
) -> dict:
    """Revoke every active session for this user EXCEPT the current device.

    This stamped only `refresh_tokens.revoked_at`, so every other device kept
    working on its unexpired ACCESS token - up to ACCESS_TOKEN_EXPIRE_MINUTES,
    and that is admin-raisable to 1440. "Sign out all other sessions" therefore
    did not sign anything out at the moment it was pressed, while the SPA
    promised "all other browsers will need to log in again". The admin-side
    DELETE /api/admin/users/{id}/sessions already went through the chokepoint
    and 401'd immediately, so the user-facing panic button was the odd one out.

    `users.sessions_invalidated_at` is what makes a revoke cover access tokens,
    and it is per-user, so it necessarily invalidates the CALLER's token too.
    That is why this follows the change_password precedent exactly: stamp via
    the chokepoint, then re-mint this device's session before returning
    (services/auth.py::change_password + routers/account.py). Without the
    re-mint the caller signs themselves out by pressing it.

    The response body stays {revoked: n} - the new session rides the httpOnly
    cookie, so frontend/src/api/account.ts needs no change.

    The re-mint CONTINUES the caller's session; it never starts one. It needs
    the caller's own live refresh cookie and keeps that session's sign-in time
    and absolute end. It used to mint a fresh session for any bearer of an
    access token, cookie or not, stamped "signed in just now": a leaked
    15-minute access token bought a refresh cookie, and pressing this before
    day 30 restarted the session lifetime indefinitely (audit 2026-11-19).
    Without a live session of its own the caller is signed out with the rest.
    """
    current = jwt_session.current_session(db, user=user, refresh_token_plain=fh_refresh)
    q = db.query(RefreshToken).filter(
        RefreshToken.user_id == user.id,
        RefreshToken.revoked_at.is_(None),
    )
    if current is not None:
        q = q.filter(RefreshToken.id != current.id)
    revoked = int(q.count())

    # The chokepoint revokes ALL rows including the caller's and stamps the
    # per-user mark; the count above is what the caller actually asked about.
    jwt_session.revoke_all_user_refresh_tokens(db, user.id)
    record_audit_event(
        db,
        event_type=AuditEventType.refresh_token_self_revoked,
        actor_user_id=user.id,
        target_type="user",
        target_id=user.id,
        metadata={"count": revoked, "reason": "self_revoked_others"},
        request=request,
    )

    if current is None:
        db.commit()
        _clear_refresh_cookie(response)
        return {"revoked": revoked}

    _access, _expires_in, refresh_plain = jwt_session.remint_session(
        db, user=user, request=request, settings=settings, continues=current
    )
    db.commit()
    _set_refresh_cookie(response, refresh_plain, db)
    return {"revoked": revoked}
