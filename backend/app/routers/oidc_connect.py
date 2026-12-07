"""Authed OIDC connect flow - `/api/account/oidc/...` (Phase 10).

Lets a user who already has a fileHeron account (via password +
optional 2FA) bind their account to one of the configured OIDC
providers. Refuses if the IdP-asserted email doesn't match the
authed user's email.

Endpoints:
- ``POST /api/account/oidc/connect/start/{provider_id}`` →
  returns ``{redirect_url}`` and sets a state cookie carrying
  ``{state}::{provider_id}::{actor_user_id}::{nonce}::{issued_at}`` so the
  callback can verify the same browser owns both ends of the round-trip.
- ``GET  /api/account/oidc/connect/callback/{provider_id}`` →
  IdP returns here. Validates state, validates the cookie's actor
  matches the currently-authed user, and hands off to
  ``handle_connect_callback``.
- ``GET    /api/account/oidc/links`` - current user's link (0 or 1).
- ``DELETE /api/account/oidc/links`` - unlink.

The callback validates the actor with ONE check: the signed state cookie
carries the user_id that initiated the round-trip, and that id is what the
binding is applied to.

This docstring used to describe a second check - that the callback requires an
authenticated session and cross-checks `cookie_user_id == authed.id` - and
called the pair defense-in-depth. That check has never existed: the callback is
a top-level browser navigation returning from the IdP, so it carries no
Authorization header and takes no user dependency. Describing a guard that is
not there is worse than having one guard, because the next person to touch this
reads the docstring and assumes the cookie is belt-and-braces rather than the
whole belt (audit 2026-07-30).

What actually protects the flow: the cookie is HMAC-signed and scoped to the
callback path, so an attacker cannot forge the actor id, and the IdP-asserted
email must still match the target user's before a bind is written. It stands in
for the session, so it honours the session's revocation mark through its issue
time and lives `oidc.STATE_TTL_SEC` by that time, not only by the browser's
max-age. Its state is recorded in Redis at start and claimed (GETDEL) by the
first callback that names it, whatever that callback's outcome - the cookie was
only deleted on success, so a failed attempt could be retried and a replay after
success could re-bind - and every outcome of such a callback deletes the cookie,
as does a callback with an unusable one. A callback naming another state or
provider claims nothing and leaves the cookie to the connect it belongs to.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Cookie, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..dependencies import get_current_user, get_db
from ..middleware.errors import AppError
from ..models.oidc_provider import OIDCProvider
from ..models.user import User
from ..redis_client import get_redis
from ..schemas.account import ConnectStartRequest
from ..schemas.common import OkResponse
from ..schemas.oidc_connect import (
    ConnectStartResponse,
    OIDCLinkItem,
    OIDCLinkResponse,
)
from ..services import jwt_session
from ..services import oidc as oidc_svc
from ..services import oidc_admin as oidc_admin_svc
from ..utils import signed_token
from ..utils.crypto import constant_time_equals, sha256_hex

logger = logging.getLogger("fileheron.routers.oidc_connect")

# The authed connect flow: /connect/start + /links + unlink are gated (need the
# Bearer session). The callback is on a SEPARATE, UNGATED router: the IdP returns
# via a top-level browser navigation that carries only cookies, so it can't satisfy
# the Bearer gate - the signed state cookie authenticates the actor instead.
router = APIRouter(prefix="/api/account/oidc", tags=["oidc-connect"])
callback_router = APIRouter(prefix="/api/account/oidc", tags=["oidc-connect"])

_CONNECT_COOKIE = "fh_oidc_connect_state"
_COOKIE_PATH = "/api/account/oidc"


# Domain separation for utils/signed_token: this payload can never verify as
# any other signed token's, and theirs never as this one.
_CONNECT_DOMAIN = b"oidc-connect\x00"


_STATE_KEY = "fh:oidc:connect:"

_UNPACKED_NOTHING: tuple[None, None, None, None, None] = (None, None, None, None, None)


def _pack(state: str, provider_id: str, user_id: int, nonce: str, issued_at: int) -> str:
    # The callback trusts cookie_user_id to authenticate the actor (no Bearer), so
    # the packed value MUST be tamper-proof - signed under JWT_SECRET through
    # the one signer every compact token uses (it carried its own HMAC copy,
    # twice, until 2026-11-08). A cookie in an older format fails closed and the
    # user retries the connect.
    payload = f"{state}::{provider_id}::{user_id}::{nonce}::{issued_at}"
    return f"{payload}.{signed_token.sign(payload.encode('utf-8'), domain=_CONNECT_DOMAIN)}"


def _unpack(
    packed: str | None,
) -> tuple[str | None, str | None, int | None, str | None, int | None]:
    if not packed or "." not in packed:
        return _UNPACKED_NOTHING
    payload, _, sig = packed.rpartition(".")
    expected = signed_token.sign(payload.encode("utf-8"), domain=_CONNECT_DOMAIN)
    if not constant_time_equals(expected, sig):
        return _UNPACKED_NOTHING
    parts = payload.split("::")
    if len(parts) != 5:
        return _UNPACKED_NOTHING
    state, provider_id, uid_str, nonce, iat_str = parts
    try:
        user_id, issued_at = int(uid_str), int(iat_str)
    except ValueError:
        return _UNPACKED_NOTHING
    return state, provider_id, user_id, nonce, issued_at


def _remember_state(state: str) -> None:
    get_redis().set(f"{_STATE_KEY}{sha256_hex(state)}", "1", ex=oidc_svc.STATE_TTL_SEC)


def _claim_state(state: str) -> bool:
    """True for the first callback that names `state`, and never again. Fails
    closed: without Redis no state can be claimed, and the user retries."""
    try:
        return get_redis().getdel(f"{_STATE_KEY}{sha256_hex(state)}") is not None
    except Exception:
        logger.warning("oidc connect: state store unavailable", exc_info=True)
        return False


def _sub_hint(sub: str) -> str:
    """Display-safe last-4 of the subject. Provider subs are often
    GUIDs we don't want to fully surface."""
    if not sub:
        return ""
    if len(sub) <= 4:
        return f"…{sub}"
    return f"…{sub[-4:]}"


def _set_state_cookie(response: Response, packed: str) -> None:
    response.set_cookie(
        key=_CONNECT_COOKIE,
        value=packed,
        max_age=oidc_svc.STATE_TTL_SEC,
        httponly=True,
        secure=settings.COOKIE_SECURE,
        samesite="lax",
        path=_COOKIE_PATH,
    )


# ---------------------------------------------------------------------------
# Connect start
# ---------------------------------------------------------------------------


@router.post("/connect/start/{provider_id}", response_model=ConnectStartResponse)
async def connect_start(
    provider_id: str,
    payload: ConnectStartRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConnectStartResponse:
    """Step-up gated, like adding a passkey: a linked identity is a standing way
    into the account, and a borrowed session could link one at an IdP whose
    email claim it can influence - the reason staff never auto-link."""
    from starlette.concurrency import run_in_threadpool

    from ..services.step_up import verify_password_or_403

    if user.oidc_provider_id and user.oidc_provider_id != provider_id:
        raise AppError(
            409,
            "OIDC_ALREADY_LINKED",
            "You're already linked to another OIDC provider - disconnect that first.",
        )
    # In the threadpool: Argon2id on the event loop freezes every stream.
    await run_in_threadpool(verify_password_or_403, db, user, payload.password, request=request)
    provider = oidc_admin_svc.get_enabled_provider(db, provider_id)
    url, state, nonce = await oidc_svc.build_authorize_url(provider, kind="connect")
    _remember_state(state)
    _set_state_cookie(response, _pack(state, provider.id, user.id, nonce, signed_token.now_epoch()))
    return ConnectStartResponse(redirect_url=url)


# ---------------------------------------------------------------------------
# Connect callback
# ---------------------------------------------------------------------------


@callback_router.get("/connect/callback/{provider_id}")
async def connect_callback(
    provider_id: str,
    request: Request,
    # Optional, so an IdP's error redirect (no `code`) reaches the handler
    # instead of failing validation into FastAPI's raw 422 body.
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
    fh_oidc_connect_state: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> RedirectResponse:
    """Browser-facing: the IdP redirects the user here, so a failure must land
    back in the SPA rather than on a raw JSON body at an /api/ URL with no way
    back (audit 2026-07-30). The account view already renders `oidc_error`."""
    try:
        return await _connect_callback_inner(provider_id, request, code, state, error, fh_oidc_connect_state, db)
    except AppError as e:
        logger.info("oidc connect callback failed provider=%s code=%s", provider_id, e.code)
        from ..services import site as site_svc

        response = RedirectResponse(
            url=f"{site_svc.get_site_url(db)}/account?oidc_error={e.code}",
            status_code=302,
        )
        # A usable cookie for another state or provider belongs to a connect
        # still in flight - a forged callback (the Lax cookie rides a top-level
        # GET) or another tab's stale return - and deleting it failed that
        # connect's real return.
        cookie_state, cookie_provider_id, *_ = _unpack(fh_oidc_connect_state)
        if cookie_state is None or (cookie_state == state and cookie_provider_id == provider_id):
            response.delete_cookie(_CONNECT_COOKIE, path=_COOKIE_PATH)
        return response


async def _connect_callback_inner(
    provider_id: str,
    request: Request,
    code: str | None,
    state: str | None,
    error: str | None,
    fh_oidc_connect_state: str | None,
    db: Session,
) -> RedirectResponse:
    # No Bearer here (IdP browser redirect carries only cookies). The actor is the
    # user_id inside the HMAC-signed state cookie - _unpack rejects a forged one.
    mismatch = AppError(401, "OIDC_STATE_MISMATCH", "OIDC connect state mismatch - please retry.")
    cookie_state, cookie_provider_id, cookie_user_id, cookie_nonce, issued_at = _unpack(fh_oidc_connect_state)
    if (
        cookie_provider_id != provider_id
        or cookie_user_id is None
        or issued_at is None
        or not cookie_state
        or not cookie_nonce
        or not state
        or cookie_state != state
    ):
        raise mismatch
    # Spent by this callback whatever happens next; a state the callback does
    # not name stays live, so a forged callback cannot burn a connect in flight.
    if not _claim_state(cookie_state):
        raise mismatch
    # After the claim: the user cancelled or refused at the IdP (RFC 6749
    # §4.1.2.1), which ends this connect like any other outcome.
    if error or not code:
        raise AppError(403, "OIDC_DENIED", "The sign-in was cancelled or refused at the identity provider.")
    if signed_token.now_epoch() - issued_at > oidc_svc.STATE_TTL_SEC:
        raise mismatch
    user = db.query(User).filter(User.id == cookie_user_id).one_or_none()
    if user is None or user.is_disabled or jwt_session.was_issued_before_revocation(user, issued_at):
        raise mismatch

    provider = oidc_admin_svc.get_enabled_provider(db, provider_id)

    await oidc_svc.handle_connect_callback(
        db,
        provider=provider,
        user=user,
        code=code,
        state_cookie=cookie_state,
        state_param=state,
        expected_nonce=cookie_nonce,
        request=request,
    )
    db.commit()

    # Land back in the SPA's account view with a flag so it can
    # surface a success toast and refresh the panel.
    from ..services import site as site_svc

    response = RedirectResponse(url=f"{site_svc.get_site_url(db)}/account?oidc_connected=1", status_code=302)
    response.delete_cookie(_CONNECT_COOKIE, path=_COOKIE_PATH)
    return response


# ---------------------------------------------------------------------------
# Link inspection / unlink
# ---------------------------------------------------------------------------


def _link_item(provider: OIDCProvider, sub: str) -> OIDCLinkItem:
    return OIDCLinkItem(
        provider_id=provider.id,
        provider_name=provider.name,
        preset=provider.preset,
        sub_hint=_sub_hint(sub),
    )


@router.get("/links", response_model=OIDCLinkResponse)
def get_links(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> OIDCLinkResponse:
    if not user.oidc_provider_id or not user.oidc_subject:
        return OIDCLinkResponse(link=None)
    provider = oidc_admin_svc.get_provider_for_user(db, user)
    if provider is None:
        # Race: provider was deleted with ON DELETE SET NULL elsewhere.
        return OIDCLinkResponse(link=None)
    return OIDCLinkResponse(link=_link_item(provider, user.oidc_subject))


@router.delete("/links", response_model=OkResponse)
def delete_link(
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    oidc_svc.unlink(db, user=user, request=request)
    db.commit()
    return {"ok": True}
