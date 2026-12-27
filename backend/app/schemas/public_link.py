"""Public-link schemas (Phase 5)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from .common import APIBaseModel

PublicLinkPolicyMode = Literal["everyone", "employees_admins", "admins_only"]


class CreatePublicLinkRequest(APIBaseModel):
    password: str | None = Field(default=None, min_length=1, max_length=255)
    download_limit: int | None = Field(default=None, gt=0, le=100_000)
    notify_on_download: bool = False
    # A readable name for the link's address, as typed; the server lowers it
    # and writes umlauts out (`public_link.normalize_slug`).
    slug: str | None = Field(default=None, max_length=200)


class UpdatePublicLinkRequest(APIBaseModel):
    """PATCH: `download_limit` omitted = no change; `download_limit_clear` =
    unlimited. `slug` omitted = no change; `slug_clear` takes the name away."""

    download_limit: int | None = Field(default=None, gt=0, le=100_000)
    download_limit_clear: bool = False
    slug: str | None = Field(default=None, max_length=200)
    slug_clear: bool = False


class CreatePublicLinkResponse(APIBaseModel):
    """Returned on creation. Not a one-time secret: the token is stored
    encrypted, and the owner and admins can read the URL (and its QR) again via
    `GET /api/shares/{id}/public-link` (`public_links:read` scope)."""

    id: str
    url: str  # absolute or path-relative; depends on APP_URL config
    # Inline SVG QR encoding `url` (no secret beyond the public URL itself).
    qr_svg: str | None = None
    # The readable address, when the link was given a name.
    named_url: str | None = None
    download_limit: int | None
    downloads_remaining: int | None
    notify_on_download: bool
    has_password: bool
    created_at: datetime


class PublicLinkResponse(APIBaseModel):
    """Metadata for the share-owner UI. ``url`` is populated for links
    created with the encrypted-token column; for legacy rows
    (created before that column shipped) it stays null and the SPA
    falls back to the "URL not stored" hint."""

    id: str
    url: str | None = None
    # Inline SVG QR of `url`; null for legacy rows where the URL can't be
    # reconstructed (token not stored encrypted).
    qr_svg: str | None = None
    download_limit: int | None
    downloads_remaining: int | None
    # How often it was downloaded, with or without a limit (counted since
    # v2.42.0), and the readable address its sender gave it, if any.
    download_count: int = 0
    slug: str | None = None
    named_url: str | None = None
    notify_on_download: bool
    has_password: bool
    locked_until: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class PublicShareFile(APIBaseModel):
    id: str
    original_filename: str
    # The folder it was uploaded from, e.g. `Photos/2026`; null = top level.
    relative_dir: str | None = None
    mime_type: str
    size_bytes: int
    state: str
    # True when the file is larger than clamd can scan, so it was released
    # WITHOUT a real antivirus verdict (see config.AV_MAX_SCAN_BYTES). The
    # UI surfaces this as an explicit warning rather than implying `clean`.
    av_unscanned: bool = False


class PublicShareResponse(APIBaseModel):
    """Anonymous landing page payload at GET /d/{token}."""

    share_id: str
    subject: str | None
    message: str | None
    # None = never-expire share (v1.1.4). SPA renders this as "Never".
    expires_at: datetime | None
    # Set while a preset expiry's clock has not started (the files are not
    # ready yet); `expires_at` is then null. See CreateShareRequest.
    expires_in_sec: int | None = None
    requires_password: bool
    unlocked: bool
    downloads_remaining: int | None
    # Global in-browser-preview switch (kv `file_preview.enabled`, admin-set,
    # default true). Gates the Preview buttons in the anonymous /d/{token} view;
    # the preview endpoint enforces it server-side too.
    preview_enabled: bool = True
    files: list[PublicShareFile]


class UnlockPublicLinkRequest(APIBaseModel):
    password: str = Field(..., min_length=1, max_length=255)


class UnlockPublicLinkResponse(APIBaseModel):
    ok: bool


class PublicDownloadTicketRequest(APIBaseModel):
    """`file_id` None = the whole share as one ZIP."""

    file_id: str | None = Field(default=None, max_length=36)


class PublicDownloadTicketResponse(APIBaseModel):
    url: str


# ---------------------------------------------------------------------------
# Admin policy schemas (post-Phase 10)
# ---------------------------------------------------------------------------


class PublicLinkAllowedUser(APIBaseModel):
    id: int
    display_name: str
    email: str
    role: str


class PublicLinkAllowedGroup(APIBaseModel):
    id: int
    name: str


class PublicLinkPolicyResponse(APIBaseModel):
    mode: PublicLinkPolicyMode
    allowed_user_ids: list[int]
    allowed_group_ids: list[int]
    allowed_users: list[PublicLinkAllowedUser]
    allowed_groups: list[PublicLinkAllowedGroup]
    # Recipients with no account (v2.21.0): `share.external_recipients.*`.
    external_recipients_enabled: bool = False
    external_recipients_offer_invite: bool = False


class UpdatePublicLinkPolicyRequest(APIBaseModel):
    mode: PublicLinkPolicyMode
    allowed_user_ids: list[int] = Field(default_factory=list)
    allowed_group_ids: list[int] = Field(default_factory=list)
    # None = leave unchanged. Optional so an SPA one release behind, which does
    # not send them, is neither refused nor read as "turn it off".
    external_recipients_enabled: bool | None = None
    external_recipients_offer_invite: bool | None = None
