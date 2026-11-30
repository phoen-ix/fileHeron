"""/api/admin/* router package.

Sub-modules:
- users          users CRUD, force-reset, GDPR erasure flow, receipt PDF
- audit          audit log list + CSV export
- oidc           OIDC provider CRUD + discovery probes
- api_tokens     token policy + admin-on-behalf-of token CRUD
- files          cross-user file inventory
- errors         server-error log: list + detail + CSV (5xx / opted-in 4xx / cron)
- mail           outbound email log: list + detail + CSV + resend
- settings       all kv-store admin settings (public-link policy, SMTP,
                 home page, share defaults, site URL, 2FA enforcement,
                 quarantine notify_admins)
- quarantine     file-level actions on infected files
- invites        invite tokens list + revoke/regenerate/resend/activate
- sessions       cross-user session oversight + revoke
- system         operator-facing health + cron history (operational audit)
- secrets        every secret's metadata (never its content)
- secret_requests  every secret request's metadata + cancel

The parent prefix `/api/admin` is set here once; sub-routers don't repeat it.
"""

from __future__ import annotations

from fastapi import APIRouter

from . import (
    analytics,
    api_tokens,
    audit,
    backup,
    crons,
    email_templates,
    errors,
    files,
    imap,
    invites,
    mail,
    oidc,
    quarantine,
    scan_guard,
    secret_requests,
    secrets,
    sessions,
    settings,
    system,
    users,
    webhooks,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])
_SUBROUTERS = (
    analytics,
    api_tokens,
    audit,
    backup,
    crons,
    email_templates,
    errors,
    files,
    imap,
    invites,
    mail,
    oidc,
    quarantine,
    scan_guard,
    secret_requests,
    secrets,
    sessions,
    settings,
    system,
    users,
    webhooks,
)
for _sub in _SUBROUTERS:
    router.include_router(_sub.router)

# Ungated sibling: see the comment on system.stream_router. main.py mounts this
# WITHOUT `dependencies=_gate`; folding it into `router` above would re-break it.
stream_router = APIRouter(prefix="/api/admin", tags=["admin"])
stream_router.include_router(system.stream_router)
