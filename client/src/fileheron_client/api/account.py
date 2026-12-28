"""Self-service profile endpoints - currently just the locale switch.

v0.8.0: factored out so the desktop language picker has a clean
helper instead of inlining the PATCH call into settings_dialog. As
parity with the SPA's Account.vue grows (display_name, default
landing page, etc.), they belong here too."""

from __future__ import annotations

from ..models import MeResponse
from .client import ApiClient


def patch_locale(api: ApiClient, locale: str, formality: str | None = None) -> MeResponse:
    """PATCH ``/api/account/locale`` body ``{locale, formality?}``.

    Backend persists to ``users.locale`` (and ``users.formality`` when a form
    of address is sent - "formal" / "informal"; leaving it out keeps the
    stored one); subsequent ``/me`` calls return the new values. Returns the
    updated MeResponse so the caller can refresh in-memory state without a
    second round trip. A server before v2.43.0 ignores ``formality``.
    """
    body: dict[str, str] = {"locale": locale}
    if formality is not None:
        body["formality"] = formality
    out = api.request_or_raise(
        "PATCH",
        "/api/account/locale",
        json=body,
    )
    return MeResponse.model_validate(out)


def get_current_api_token(api: ApiClient) -> dict | None:
    """GET ``/api/account/api-tokens/current`` - metadata about the API token
    this client is authenticated with (``id, name, last4, created_at,
    last_used_at, status``), so Settings can show which token it's running on.

    Returns ``None`` when the call doesn't yield a token: a server too old to
    expose the endpoint (404) or a non-token (password) session (400). Callers
    fall back to the locally-derivable prefix/last4."""
    resp = api.request(
        "GET",
        "/api/account/api-tokens/current",
        retry_on_401=False,
    )
    if resp.status_code != 200:
        return None
    try:
        return resp.json()
    except ValueError:
        return None
