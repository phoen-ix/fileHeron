"""Account self-service schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from ..models.user import Locale, UserRole
from .auth import PASSWORD_MAX
from .common import APIBaseModel
from .two_factor import TotpEnableRequest
from .types import EmailLike


class SecretLimitsResponse(APIBaseModel):
    """The admin's secret ceilings, for the compose form (v2.24.0)."""

    max_views: int
    max_expiry_days: int
    max_lifetime_days: int
    passphrase_failure_mode: str
    passphrase_max_failures: int


class MeResponse(APIBaseModel):
    id: int
    email: str
    display_name: str
    role: UserRole
    locale: Locale
    # The person's own choice of "Sie" or "du" where their language has both
    # (`formal` / `informal`); null = as the instance says (`formality_default`
    # in the public config).
    formality: str | None = None
    email_verified: bool
    is_disabled: bool
    created_at: datetime
    last_login_at: datetime | None
    quota_bytes: int | None
    # Derived from the public-link policy. SPA hides the inline-create
    # toggle in /share/new when False. Re-evaluated on every /me fetch
    # so policy changes propagate on the next refresh.
    can_create_public_link: bool = True
    # Recipients with no account (v2.21.0). `can_share_external`: the compose
    # form may offer "send a download link to <address>" - the instance switch
    # AND the public-link policy AND staff. `offer_invite_on_external`: it also
    # asks the sender whether to invite that address as a client account.
    can_share_external: bool = False
    offer_invite_on_external: bool = False
    # Per-user post-login destination. NULL = use system default.
    # Validated against `services/account_prefs.ALLOWED_LANDING_ROUTES`
    # in the PATCH endpoint.
    default_landing_page: str | None = None
    # Global flag from `app_settings.home_page.enabled`. When False
    # the SPA hides the home option in the landing-page picker, makes
    # the brand mark non-clickable, and bounces `/` forward.
    home_page_enabled: bool = True
    # True when the active 2FA policy applies to this user and they
    # haven't enabled TOTP yet. The SPA route guard reads this and
    # redirects to /account/2fa/forced. Computed live by
    # `services.twofa_policy.is_2fa_required` - flips false on the
    # next /me hydration after the user finishes setup.
    requires_2fa: bool = False
    # Default state for the per-share "Notify recipient(s)" checkbox on
    # the create-share form. Sourced from the kv
    # `share.notify_recipients_default` (admin-editable). The SPA uses
    # this to pre-check the checkbox; the sender can still override
    # per share.
    share_notify_recipients_default: bool = True
    # How many days the company keeps what a client sends it (kv
    # `sharing.client_upload_retention_days`, admin-editable; 0 = until
    # someone ends it). A client is not asked for an expiry: the upload form
    # states this instead.
    client_upload_retention_days: int = 30
    # Whether self-service email change is enabled (kv
    # `email_change.self_service`, admin-editable). When False the SPA
    # hides the "Change email" block on the Account page. Admin-initiated
    # email change is unaffected.
    can_change_own_email: bool = False
    # Global in-browser-preview switch (kv `file_preview.enabled`, admin-set,
    # default true). When False the SPA hides every Preview button; the preview
    # endpoints also refuse server-side (403). Re-read on each /me hydration.
    file_preview_enabled: bool = True
    # v1.24.0: True when the share-approval workflow is on AND this user is in
    # the approver set. Drives the "Approvals" nav entry + approve/reject UI.
    can_approve_shares: bool = False
    # Per-admin collapsible-sidebar mode. NULL = system default (accordion).
    # Validated against `services/account_prefs.ADMIN_NAV_MODES` in the PATCH
    # endpoint. Only meaningful for admins; harmless null for everyone else.
    admin_nav_collapse_mode: str | None = None
    # Set of currently-open sidebar category keys, synced across devices.
    # NULL = never set (client uses the mode's default). [] = all collapsed
    # (explicit, distinct from NULL).
    admin_nav_open_categories: list[str] | None = None
    # Secrets (v2.24.0). `secrets_enabled` shows the Secrets nav entry (anyone
    # may RECEIVE one); `can_send_secrets` the compose button;
    # `can_send_secrets_external` the address + link options; `secret_limits`
    # the ceilings the compose form enforces before the server does.
    secrets_enabled: bool = False
    can_send_secrets: bool = False
    can_send_secrets_external: bool = False
    secret_limits: SecretLimitsResponse | None = None


class ChangePasswordRequest(APIBaseModel):
    current_password: str = Field(..., min_length=1, max_length=PASSWORD_MAX)
    new_password: str = Field(..., min_length=12, max_length=PASSWORD_MAX)


class RequestEmailChangeRequest(APIBaseModel):
    """Body for POST /api/account/email - self-service email change.
    Re-authenticates with the current password before staging the change."""

    new_email: EmailLike
    current_password: str = Field(..., min_length=1, max_length=PASSWORD_MAX)


class TotpEnableStepUpRequest(TotpEnableRequest):
    """Body for POST /api/account/2fa/enable: the first code from the new
    authenticator, and the current password. Enrolling TOTP took a session
    alone, so a borrowed one could put its own authenticator on the account -
    after which the owner's next sign-in asked for a code they never had, and
    nobody could reset it. Registering a passkey already cost the password."""

    password: str = Field(..., min_length=1, max_length=PASSWORD_MAX)


class ConnectStartRequest(APIBaseModel):
    """Body for POST /api/account/oidc/connect/start/{provider_id}: the current
    password, for the reason `TotpEnableStepUpRequest` gives - a linked SSO
    identity is a standing way into the account."""

    password: str = Field(..., min_length=1, max_length=PASSWORD_MAX)


class UpdateLocaleRequest(APIBaseModel):
    """Body for PATCH /api/account/locale. `formality` left out = unchanged;
    null = back to the instance's default."""

    locale: Locale
    formality: Literal["formal", "informal"] | None = None


class UpdateDisplayNameRequest(APIBaseModel):
    """Body for PATCH /api/account/display-name."""

    display_name: str = Field(..., min_length=1, max_length=120)


class UpdateDefaultLandingPageRequest(APIBaseModel):
    """Body for PATCH /api/account/default-landing-page.

    `null` clears the preference (user falls back to system default).
    Otherwise must be one of `services/account_prefs.ALLOWED_LANDING_ROUTES`.
    The route handler additionally refuses `"home"` when the admin
    has disabled the home page.
    """

    default_landing_page: str | None = None


class UpdateAdminNavModeRequest(APIBaseModel):
    """Body for PATCH /api/account/admin-nav-mode.

    `null` clears the preference (system default = accordion). Otherwise must
    be one of `services/account_prefs.ADMIN_NAV_MODES`; the route handler
    validates and returns 400 INVALID_ADMIN_NAV_MODE on a bad value (rather
    than a Pydantic 422, mirroring how `default-landing-page` validates).
    """

    mode: str | None = None


class UpdateAdminNavOpenRequest(APIBaseModel):
    """Body for PATCH /api/account/admin-nav-open.

    `open` is the set of open category keys. `[]` is a valid explicit value
    (all collapsed). Each key must be in
    `services/account_prefs.ADMIN_NAV_CATEGORIES`; the route returns 400
    INVALID_ADMIN_NAV_CATEGORY otherwise.
    """

    open: list[str] = Field(default_factory=list)


class InviteRequest(APIBaseModel):
    """Body for POST /api/account/invite (employees+admins only).

    `target_role` defaults to client. `initial_group_ids` (optional) lets the
    inviter pre-assign group memberships that get applied when the invite is
    consumed.
    """

    email: EmailLike
    display_name_hint: str = Field(..., min_length=1, max_length=120)
    target_role: UserRole = UserRole.client
    initial_group_ids: list[int] = Field(default_factory=list)


class ChangePasswordResponse(APIBaseModel):
    """The session is re-minted in the same request (see jwt_session's
    revoke-then-remint note), so the new access token comes back here."""

    ok: bool = True
    access_token: str
    expires_in_seconds: int


class ChangeEmailResponse(APIBaseModel):
    ok: bool = True
    applied: bool
    mode: str


class CancelEmailChangeResponse(APIBaseModel):
    ok: bool = True
    cancelled: int


class PendingEmailChange(APIBaseModel):
    new_email: str
    expires_at: str


class PendingEmailChangeResponse(APIBaseModel):
    """GET /api/account/email - the caller's own live pending change, if any.
    Its own route rather than a `/me` field: only the account page needs it,
    and `/me` is fetched on every navigation."""

    pending: PendingEmailChange | None = None


class CreateInviteResponse(APIBaseModel):
    ok: bool = True
    email: str
    expires_at: str


class InviteInfoResponse(APIBaseModel):
    """What the invitation form says before anything is sent: how long a link
    stays valid (the admin's setting), and whether this instance sends the mail
    at all - false in production with no mail server, where the invitation is
    created and nothing leaves."""

    valid_hours: int
    sends_mail: bool


class StreamTokenResponse(APIBaseModel):
    """Signed `?token=` for EventSource, which cannot send an Authorization
    header. See services/sse_token."""

    token: str
