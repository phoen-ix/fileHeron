"""What a sign-in decides before the main window opens, free of Tk so the
Linux test leg can run it."""

from __future__ import annotations

from .. import api as api_pkg
from .._trace import trace
from ..api import ApiClient, ApiError
from ..models import MeResponse


def password_session_me(api: ApiClient) -> MeResponse:
    """``/me`` for a session a password sign-in just opened - or a refusal.

    While the 2FA policy requires an enrolment the account has not done, the
    server lets that session read /me and answers every other route with 403
    TWOFA_SETUP_REQUIRED; the desktop app cannot enrol, so it opened a main
    window in which the Inbox, the Outbox and Create share all failed. Refuse
    here instead, with the code whose message says where to enrol, and end the
    session on the server rather than leave it to expire. An API token is not
    gated, so only a password session comes here. Runs on the sign-in worker.
    """
    me = api_pkg.me(api)
    if not me.requires_2fa:
        return me
    try:
        api_pkg.logout(api, timeout=5.0)
    except Exception as exc:
        trace(f"logout of the 2FA-gated session failed (non-fatal): {exc!r}")
    api.close()
    raise ApiError(
        status_code=403,
        code="TWOFA_SETUP_REQUIRED",
        message="Two-factor authentication must be set up before this account can sign in here.",
    )
