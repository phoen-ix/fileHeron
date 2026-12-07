"""OIDC login endpoints - `/api/auth/oidc/start/{provider_id}` and
`/api/auth/oidc/callback/{provider_id}`.

Browser flow:
1. SPA renders one button per enabled provider on the login page.
2. Click → SPA navigates to `/api/auth/oidc/start/{provider_id}`.
3. Backend validates the provider, redirects 302 to the IdP with a
   short-lived state cookie containing the state nonce + provider_id.
4. IdP authenticates, redirects back to
   `/api/auth/oidc/callback/{provider_id}`.
5. Backend exchanges the code, mints session cookies, redirects home.

Phase 10 changes vs Phase 7/9:
- `provider_id` in path lets us run multiple IdPs concurrently.
- The state cookie stores `{state}::{provider_id}::{nonce}` so a stale cookie
  pointing at provider A can't be replayed against provider B's
  callback.
- Anonymous callback never creates a user - see
  `services/oidc.py::handle_callback`.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Cookie, Depends, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..dependencies import get_db
from ..middleware.errors import AppError
from ..services import auth as auth_svc
from ..services import jwt_session
from ..services import oidc as oidc_svc
from ..services import oidc_admin as oidc_admin_svc
from ..services import rate_limit as rate_limit_svc

logger = logging.getLogger("fileheron.routers.oidc")

router = APIRouter(prefix="/api/auth/oidc", tags=["oidc"])


def _pack_state(state: str, provider_id: str, nonce: str) -> str:
    return f"{state}::{provider_id}::{nonce}"


def _unpack_state(
    packed: str | None,
) -> tuple[str | None, str | None, str | None]:
    if not packed:
        return None, None, None
    parts = packed.split("::")
    if len(parts) != 3:
        # Old-format cookie (pre-nonce deploy) - refuse cleanly so the
        # user retries; better than silently skipping nonce check.
        return None, None, None
    state, provider_id, nonce = parts
    return state, provider_id, nonce


@router.get("/start/{provider_id}")
async def start(
    provider_id: str,
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """The login page navigates the browser here, so a failure - provider gone
    or switched off, discovery down - goes back to the login page like a failed
    callback does, not as a JSON body at an /api/ URL."""
    try:
        provider = oidc_admin_svc.get_enabled_provider(db, provider_id)
        url, state, nonce = await oidc_svc.build_authorize_url(provider, kind="login")
    except AppError as e:
        logger.info("oidc start failed provider=%s code=%s", provider_id, e.code)
        return _error_redirect(db, e.code)
    response = RedirectResponse(url=url, status_code=302)
    response.set_cookie(
        key=oidc_svc.STATE_COOKIE,
        value=_pack_state(state, provider.id, nonce),
        max_age=oidc_svc.STATE_TTL_SEC,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        path="/api/auth/oidc",
    )
    return response


def _error_redirect(db: Session, code: str, *, path: str = "/login") -> RedirectResponse:
    """Send a failed callback back into the SPA with the error code.

    This route is reached by the IdP redirecting a BROWSER, so an AppError left
    the user staring at a raw JSON error body on an /api/ URL with no way back
    - no nav, no retry, and (for OIDC_NO_ACCOUNT, the expected outcome for
    anyone without an invite) no explanation. 302 back to the SPA and let it
    render the message it already has translations for (audit 2026-07-30)."""
    from ..services import site as site_svc

    return RedirectResponse(url=f"{site_svc.get_site_url(db)}{path}?oidc_error={code}", status_code=302)


@router.get("/callback/{provider_id}")
async def callback(
    provider_id: str,
    request: Request,
    # Optional, so an IdP's error redirect reaches the handler: required, it
    # failed validation first and the browser was shown FastAPI's raw 422.
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    fh_oidc_state: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    try:
        return await _callback_inner(provider_id, request, code, state, error, fh_oidc_state, db)
    except AppError as e:
        logger.info("oidc callback failed provider=%s code=%s", provider_id, e.code)
        return _error_redirect(db, e.code)


async def _callback_inner(
    provider_id: str,
    request: Request,
    code: str | None,
    state: str | None,
    error: str | None,
    fh_oidc_state: str | None,
    db: Session,
) -> RedirectResponse:
    provider = oidc_admin_svc.get_enabled_provider(db, provider_id)

    cookie_state, cookie_provider_id, cookie_nonce = _unpack_state(fh_oidc_state)
    if cookie_provider_id != provider.id or not cookie_nonce or not state or cookie_state != state:
        raise AppError(
            401,
            "OIDC_STATE_MISMATCH",
            "OIDC state mismatch - try again.",
        )
    # RFC 6749 §4.1.2.1: an IdP that hands over no code - the user cancelled
    # or refused consent - redirects back with `error` and no `code`.
    if error or not code:
        raise AppError(403, "OIDC_DENIED", "The sign-in was cancelled or refused at the identity provider.")

    user = await oidc_svc.handle_callback(
        db,
        provider=provider,
        code=code,
        state_cookie=cookie_state,
        state_param=state,
        expected_nonce=cookie_nonce,
        request=request,
    )

    from ..services import site as site_svc

    # A user with a second factor must present it, whatever the first factor
    # was. This path used to finalize outright, so enabling 2FA did nothing at
    # all for anyone signing in through SSO - silently, which is the worst
    # version. `twofa_policy.is_2fa_required` is the WRONG predicate here: it
    # returns False once the user HAS a second factor, because it answers "must
    # they still set one up". `second_factor_methods` asks what the password
    # flow asks - TOTP, or a passkey while passkey sign-in counts it as 2FA.
    methods = auth_svc.second_factor_methods(db, user)
    if methods:
        # NB: record_success is NOT called yet. It clears failed_login_count and
        # locked_until, so calling it at the first factor would hand a failing
        # second factor a freshly reset lockout counter.
        pending = jwt_session.create_pending_2fa_token(user.id, settings, via="oidc")
        db.commit()
        # The pending token rides the URL because the browser is mid-redirect
        # and holds no session yet. It is why that token grants nothing on its
        # own and lives five minutes. `methods` only tells the page what to
        # offer; the routes behind it check for themselves.
        resp = RedirectResponse(
            url=(f"{site_svc.get_site_url(db)}/login/2fa?pending={pending}&methods={','.join(methods)}"),
            status_code=302,
        )
        resp.delete_cookie(oidc_svc.STATE_COOKIE, path="/api/auth/oidc")
        return resp

    rate_limit_svc.record_success(db, user=user)
    # The access token is deliberately discarded: the browser gets only the
    # httpOnly refresh cookie, and the SPA exchanges it on first paint.
    _access, _expires_in, refresh_plain = auth_svc.finalize_successful_login(
        db,
        user=user,
        request=request,
        settings=settings,
        via="oidc",
    )
    db.commit()

    response = RedirectResponse(url=f"{site_svc.get_site_url(db)}/", status_code=302)
    jwt_session.set_refresh_cookie(response, refresh_plain, db)
    # No access-token cookie here. There used to be a `fh_oidc_access` cookie
    # carrying the raw JWT with httponly=False and path=/, commented "SPA reads
    # + clears on landing" - but the SPA never read it and never touches
    # document.cookie at all, so it was dead weight that also handed any XSS on
    # the origin a live bearer token for the token's full lifetime (audit
    # 2026-07-30). The SPA cold-loads through auth.bootstrap() -> refreshOnce(),
    # which mints an access token from the httpOnly fh_refresh cookie set above,
    # exactly like every other login flow.
    response.delete_cookie(oidc_svc.STATE_COOKIE, path="/api/auth/oidc")
    # Clear any cookie left in browsers from before that change.
    response.delete_cookie("fh_oidc_access", path="/")
    return response


# (Removed an unauthenticated `_test_reset_discovery` HTTP hook - finding
# L2. Tests clear the cache by calling `oidc_svc.reset_discovery_cache()`
# directly via the conftest autouse fixture, so the endpoint was dead
# weight that let anyone flush the discovery cache repeatedly.)
