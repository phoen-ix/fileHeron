"""FastAPI app factory. Boot order:
1. Configure logging.
2. Build app + register middleware (security headers / request ID / gzip).
3. Register exception handler (envelope shape).
4. Register routers.

The SPA is served by the separate frontend nginx container; this app does not
serve static files.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import Depends, FastAPI
from sqlalchemy.exc import TimeoutError as SAPoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import settings
from .database import SessionLocal, engine, request_thread_limit
from .middleware.admission import AdmissionMiddleware
from .middleware.body_limit import BodyLimitMiddleware
from .middleware.errors import (
    AppError,
    app_error_handler,
    http_exception_handler,
    pool_busy_handler,
    unhandled_exception_handler,
)
from .middleware.gzip import SelectiveGZipMiddleware
from .middleware.request_id import RequestIdMiddleware
from .middleware.scan_guard import ScanGuardMiddleware
from .middleware.security_headers import SecurityHeadersMiddleware
from .routers import (
    account,
    admin,
    auth,
    branding,
    files,
    groups,
    health,
    metrics,
    notification_subscriptions,
    notifications,
    oidc,
    oidc_connect,
    public,
    public_links,
    public_secret_requests,
    public_secrets,
    secret_requests,
    secrets,
    setup,
    shares,
    telemetry,
    tus_hooks,
    uploads,
    users,
    webauthn,
)
from .routers.admin.backup import _MAX_IMPORT_BYTES
from .routers.admin.settings.branding import _LOGO_MAX_BYTES
from .services import settings_registry
from .services.admin_bootstrap import bootstrap_admin_if_configured
from .services.twofa_enforcement import require_2fa_complete
from .utils.logger import configure_logging
from .version import VERSION as _APP_VERSION


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging(settings.LOG_LEVEL)
    # Fewer handlers at once than the pool has connections - see
    # `database.request_thread_limit`.
    anyio.to_thread.current_default_thread_limiter().total_tokens = request_thread_limit()
    db = SessionLocal()
    try:
        bootstrap_admin_if_configured(db)
        # A postponed update keeps maintenance ON across the hand-off, because
        # the image pull is precisely when a new upload must not start. THIS
        # container starting is the hand-off concluding, so it is what lifts the
        # gate again (audit 2026-07-30, flow-maintenance-5). No-op unless
        # maintenance was set by that flow.
        from .services import maintenance as maintenance_svc

        try:
            maintenance_svc.clear_maintenance_after_update(db)
        except Exception:
            logging.getLogger("fileheron.startup").exception("could not lift post-update maintenance")
    finally:
        db.close()
    yield
    # Close the pool's connections properly on the way out. Left to process exit,
    # every pooled connection showed up in MariaDB's log as "Aborted connection"
    # on each update and restart.
    engine.dispose()


_disable_docs = settings.is_production

app = FastAPI(
    title="fileHeron",
    version=_APP_VERSION,
    docs_url=None if _disable_docs else "/docs",
    redoc_url=None if _disable_docs else "/redoc",
    openapi_url=None if _disable_docs else "/openapi.json",
    lifespan=lifespan,
)

# Request body caps (middleware/body_limit.py). FastAPI buffers a body before
# auth runs, so these bound what an anonymous caller can make the process hold.
# The default covers every JSON body (the largest, the legal pages, is four
# 50,000-character texts); each multipart upload route gets its own limit plus
# room for the framing, so it still answers its own "too large".
_MIB = 1024 * 1024
_MULTIPART_HEADROOM = _MIB
_DIRECT_UPLOAD_CEILING = settings_registry.BY_KEY[settings_registry.K.MAX_DIRECT_UPLOAD_BYTES].max
assert _DIRECT_UPLOAD_CEILING is not None  # the tunable is clamped to it; no ceiling needs a cap decided here
BODY_LIMIT_DEFAULT = _MIB
BODY_LIMIT_CAPS = {
    "/api/telemetry/": 64 * 1024,
    # tusd puts the client's request headers into the hook JSON; Go caps a
    # header block at 1 MiB.
    "/api/internal/tus-hooks": 2 * _MIB,
    "/api/uploads/direct": _DIRECT_UPLOAD_CEILING + _MULTIPART_HEADROOM,
    "/api/admin/backup/import": _MAX_IMPORT_BYTES + _MULTIPART_HEADROOM,
    "/api/admin/settings/branding/logo": _LOGO_MAX_BYTES + _MULTIPART_HEADROOM,
}

# Outer-most first to inner-most: security_headers wraps everything (so error
# responses still get the headers); request_id provides correlation; gzip is
# innermost so error envelopes get compressed too. Gzip is SELECTIVE - it skips
# file-download responses (gzipping a multi-GB binary is pointless + defeats
# FileResponse sendfile, making downloads crawl).
app.add_middleware(SelectiveGZipMiddleware, minimum_size=1024)
# Inside the scan guard, so a blocked source still gets its plain 404.
app.add_middleware(BodyLimitMiddleware, default=BODY_LIMIT_DEFAULT, caps=BODY_LIMIT_CAPS)
# Inside the scan guard (a blocked source keeps its plain 404 and takes no
# slot), outside everything that reads a body or touches the database.
app.add_middleware(AdmissionMiddleware, limit=request_thread_limit(), max_wait_sec=settings.REQUEST_QUEUE_WAIT_SEC)
# scan_guard sits INSIDE request_id + security_headers on purpose: its refusal
# response then picks up the request id and every security header on the way out,
# which is what makes a blocked request byte-identical to a genuine 404. It is
# also OUTSIDE Starlette's ExceptionMiddleware, so a short-circuited response
# never reaches the error handlers - no error_log row, no ARQ job, no feedback
# loop. See middleware/scan_guard.py.
app.add_middleware(ScanGuardMiddleware)
app.add_middleware(RequestIdMiddleware)
app.add_middleware(SecurityHeadersMiddleware, is_production=settings.is_production)

# Exception handlers - AppError + framework HTTPException → envelope (the latter
# also reaches the error-capture path); everything else → 500 with envelope.
app.add_exception_handler(AppError, app_error_handler)
# A pool checkout that timed out (sqlalchemy.exc.TimeoutError): busy, not broken.
app.add_exception_handler(SAPoolTimeout, pool_busy_handler)
app.add_exception_handler(StarletteHTTPException, http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

# Routers
#
# Routes that should be reachable while 2FA setup is required (so the
# user can actually finish setup, log in, and read /me to learn the
# requirement) are mounted WITHOUT the gate. Everything else gets the
# `require_2fa_complete` dependency, which raises 403 TWOFA_SETUP_REQUIRED
# when the active policy applies to the user and they haven't enabled
# TOTP yet.
_gate = [Depends(require_2fa_complete)]

# Exempt: needs to be reachable for setup / login / health-checks.
app.include_router(health.router)
app.include_router(metrics.router)  # gated internally (scraper token / IP allowlist)
app.include_router(setup.router)  # anonymous wizard for first admin
app.include_router(auth.router)
app.include_router(account.setup_router)  # /me + /2fa/* + /locale only
app.include_router(public.router)  # anonymous public-link landing
app.include_router(public_secrets.router)  # anonymous secret peek/reveal (token in the body)
app.include_router(public_secret_requests.router)  # anonymous request peek/answer (token in the body)
app.include_router(notification_subscriptions.router)  # anonymous, token-authed
app.include_router(branding.router)  # anonymous logo + legal pages
app.include_router(telemetry.router)  # anonymous SPA client-404 beacon
app.include_router(tus_hooks.router)  # internal HMAC-gated
app.include_router(oidc.router)  # anonymous OIDC login
app.include_router(webauthn.auth_router)  # WebAuthn login flow
app.include_router(webauthn.signin_router)  # passkey sign-in (anonymous, switch-gated)

# Subject to the gate.
# account.router carries everything /api/account/* EXCEPT the setup routes
# above - notably /invite and the API-token endpoints. Mounting the whole
# module ungated is what made mandatory 2FA bypassable: mint a token from an
# ungated route, then use it everywhere, since require_2fa_complete
# short-circuits for api_token auth (audit 2026-07-30).
app.include_router(account.router, dependencies=_gate)
app.include_router(uploads.router, dependencies=_gate)
app.include_router(files.router, dependencies=_gate)
# files.download_router intentionally NOT gated: the GET /download
# endpoint authenticates via a signed `?dt=` token (browser <a href>)
# OR bearer + inline 2FA check for JWT clients. The gate's
# get_actor() requires the Authorization header, which the signed-URL
# flow can't provide.
app.include_router(files.download_router)
app.include_router(shares.router, dependencies=_gate)
app.include_router(public_links.router, dependencies=_gate)
app.include_router(secrets.router, dependencies=_gate)
app.include_router(secret_requests.router, dependencies=_gate)
app.include_router(users.router, dependencies=_gate)
app.include_router(groups.router, dependencies=_gate)
app.include_router(notifications.router, dependencies=_gate)
# notifications.stream_router intentionally NOT gated: the SSE endpoint
# auths via a signed `?token=` (EventSource can't send Authorization
# headers) OR bearer for curl/CI. Same pattern as files.download_router.
app.include_router(notifications.stream_router)
app.include_router(admin.router, dependencies=_gate)
# admin.stream_router intentionally NOT gated, same reason as
# notifications.stream_router above: EventSource cannot send an Authorization
# header, so the route auths via a signed `?token=` and checks admin itself.
app.include_router(admin.stream_router)
app.include_router(oidc_connect.router, dependencies=_gate)
# The connect callback is a top-level IdP browser redirect (cookies only, no
# Bearer); it authenticates via the signed state cookie, so it stays OUTSIDE _gate.
app.include_router(oidc_connect.callback_router)
app.include_router(webauthn.account_router, dependencies=_gate)
