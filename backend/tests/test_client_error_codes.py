"""The desktop client must translate the error codes it can actually receive.

`test_error_code_i18n_coverage.py` does this for the SPA and is airtight there:
244 codes, zero missing, zero stale, en == de, empty allowlist. Nothing did it
for the desktop client, and the client had 184 of the 244 - so a German user hit
an untranslated path and got the backend's English prose, which is the SPA's own
pre-audit failure mode one surface over.

Scoped, not blanket. The client is a non-admin surface and implements neither
OIDC nor WebAuthn (out of scope for v1, see docs/engineering/desktop-client.md), so those codes are
excluded structurally rather than by hand. What remains that the client still
cannot reach is DECLARED below with a reason, so the exemption is reviewed
rather than implied - the same shape `test_wrong_secret_routes.py` uses when it
requires each wrong-secret code to be declared against the route it comes from.
"""

from __future__ import annotations

import ast
import json
import pathlib
import re

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[2]
_APP = _REPO / "backend" / "app"
_CLIENT_SRC = _REPO / "client" / "src" / "fileheron_client"
_CLIENT_LOCALES = _CLIENT_SRC / "locales"

pytestmark = pytest.mark.skipif(not _CLIENT_LOCALES.is_dir(), reason="client/ is not present in this checkout")

# Raised outside routers/admin/ but only reachable from an admin surface, so the
# heuristic below over-includes them. Each needs a reason, not just an entry.
_NOT_CLIENT_REACHABLE = {
    "ALLOWLIST_ENTRY_NOT_FOUND": "admin /admin/ip-blocks allowlist",
    "ALLOWLIST_FULL": "admin /admin/ip-blocks allowlist",
    "ALLOWLIST_INVALID": "admin /admin/ip-blocks allowlist",
    "IP_BLOCK_NOT_FOUND": "admin /admin/ip-blocks",
    "SCAN_GUARD_INVALID_MODE": "admin /admin/settings/scan-guard",
    "SCAN_GUARD_NO_SIGNALS": "admin /admin/settings/scan-guard",
    "INVALID_ADMIN_NAV_CATEGORY": "admin nav preferences",
    "INVALID_ADMIN_NAV_MODE": "admin nav preferences",
    "NO_ONE_CLICK_UNSUBSCRIBE": ("notification-subscription routes; the client has no preferences UI"),
    "EXTERNAL_RECIPIENTS_DISABLED": (
        "raised only for `recipients.emails` on POST /api/shares, which the desktop client never sends"
    ),
    "EXTERNAL_RECIPIENT_NEEDS_LINK": (
        "raised only for `recipients.emails` on POST /api/shares, which the desktop client never sends"
    ),
    "STEP_UP_REQUIRED": (
        "step-up re-auth gates backup export/import, erasure, API-token creation "
        "and self-update - the client calls none of those routes"
    ),
    "SECRET_ANSWER_NO_LINK": (
        "raised only by POST /api/secrets/{id}/link, which the desktop client never calls (it only reads links back)"
    ),
    "CONCATENATION_REFUSED": (
        "raised by the tus pre-create hook only for an `Upload-Concat` creation, "
        "which the desktop client's tus code never sends"
    ),
    "DOWNLOAD_TICKET_REQUIRED": (
        "raised only on the anonymous /api/public/{token} download routes; the "
        "desktop client creates and shows links but never downloads through one"
    ),
}

# Admin-only service modules, mirroring test_error_code_i18n_coverage.py.
_ADMIN_SERVICES = (
    "config_backup",
    "quarantine_admin",
    "oidc_admin",
    "user_management",
    "erasure",
    "file_admin",
    "settings_registry",
    "cron_schedule",
    "release_apply",
    "email_placeholders",
    "imap_config",
    "webhook",
    "anomaly",
    "analytics",
)
_CODE = re.compile(r'AppError\(\s*\d+\s*,\s*"([A-Z][A-Z0-9_]+)"')
# The client implements neither flow, so these can never surface in it.
_OUT_OF_SCOPE_PREFIXES = ("OIDC_", "WEBAUTHN_", "PASSKEY_")
# ...except where a flow the client DOES use answers with one. Each needs the
# route it comes from.
_REACHABLE_DESPITE_PREFIX = {
    "WEBAUTHN_REQUIRED": (
        "POST /api/auth/login answers it to a password sign-in whose second "
        "factor is a passkey, once passkey sign-in is on (v2.27.0)"
    ),
}


def _client_reachable() -> set[str]:
    reachable: set[str] = set()
    for path in _APP.rglob("*.py"):
        rel = str(path.relative_to(_APP))
        if rel.startswith("routers/admin/"):
            continue
        if any(svc in rel for svc in _ADMIN_SERVICES):
            continue
        reachable |= set(_CODE.findall(path.read_text(encoding="utf-8")))
    return {c for c in reachable if not c.startswith(_OUT_OF_SCOPE_PREFIXES) or c in _REACHABLE_DESPITE_PREFIX} - set(
        _NOT_CLIENT_REACHABLE
    )


def _errors(locale: str) -> dict:
    return json.loads((_CLIENT_LOCALES / f"{locale}.json").read_text(encoding="utf-8"))["errors"]


def test_the_scan_is_not_vacuous():
    """A regex that stops matching, or a moved app/ tree, would leave every
    assertion below trivially satisfied."""
    assert len(_client_reachable()) > 100


@pytest.mark.parametrize("locale", ["en", "de"])
def test_every_client_reachable_code_is_translated(locale):
    missing = sorted(_client_reachable() - set(_errors(locale)))
    assert not missing, (
        f"the desktop client has no {locale} text for these, so the user sees "
        f"the backend's raw English prose: {missing}"
    )


def test_the_client_locales_agree_on_the_error_keyset():
    en, de = set(_errors("en")), set(_errors("de"))
    assert en == de, {"en_only": sorted(en - de), "de_only": sorted(de - en)}


def test_every_declared_exemption_is_still_a_real_code():
    """A stale exemption is a hole waiting for the name to be reused, and hides
    the fact that the code was renamed rather than handled."""
    all_codes: set[str] = set()
    for path in _APP.rglob("*.py"):
        all_codes |= set(_CODE.findall(path.read_text(encoding="utf-8")))
    stale = sorted((set(_NOT_CLIENT_REACHABLE) | set(_REACHABLE_DESPITE_PREFIX)) - all_codes)
    assert not stale, f"these are exempted but the backend no longer raises them: {stale}"


# --- codes the client makes up itself -----------------------------------------


def _codes_in(node: ast.AST) -> set[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]+", node.value):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _codes_in(node.body) | _codes_in(node.orelse)
    return set()


def _client_raised() -> set[str]:
    """Every code the client builds an ApiError with on its own - a `code=`
    keyword, or an assignment to `code` - whichever branch of a conditional
    it sits in. The backend scan above never sees these, so RESUME_PROBE_FAILED,
    MALFORMED_RESPONSE, SESSION_EXPIRED and the no-envelope HTTP_ERROR had no
    text at all and showed English, or a proxy's raw page (audit 2026-12, C1-10)."""
    found: set[str] = set()
    for path in _CLIENT_SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            is_code_kw = isinstance(node, ast.keyword) and node.arg == "code"
            is_code_assign = isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "code" for t in node.targets
            )
            if is_code_kw or is_code_assign:
                found |= _codes_in(node.value)
    return found


def test_the_client_scan_sees_both_kinds_of_site():
    """A `code=` keyword (the resume refusal) and a conditional assigned to
    `code` (the no-envelope fallback): a scan that loses either is vacuous."""
    assert {"RESUME_PROBE_FAILED", "HTTP_ERROR"} <= _client_raised()


@pytest.mark.parametrize("locale", ["en", "de"])
def test_every_code_the_client_raises_itself_is_translated(locale):
    missing = sorted(_client_raised() - set(_errors(locale)))
    assert not missing, f"the desktop client raises these itself but has no {locale} text for them: {missing}"
