"""Share request / response schemas.

Phase 4: recipients are a multi-target structure with both user_ids
and group_ids. A share must have at least one of either."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from ..models.share import ShareKind, ShareState
from .common import APIBaseModel
from .types import EmailLike


class ShareRecipientsRequest(APIBaseModel):
    # Bounded so a single request can't submit an enormous recipient list that
    # gets fully buffered + bulk-loaded (audit L17). 1000 is far above any real
    # single-org share.
    user_ids: list[int] = Field(default_factory=list, max_length=1000)
    group_ids: list[int] = Field(default_factory=list, max_length=1000)
    # Addresses with no account, mailed the share's public link (v2.21.0, off
    # unless `share.external_recipients.enabled`). Optional with a default, so
    # a client that predates it is unaffected. Bounded far lower than the id
    # lists: each one is an outbound mail to an arbitrary address.
    # The one copy of the per-share cap (services/external_recipients had an unused second).
    emails: list[EmailLike] = Field(default_factory=list, max_length=20)

    @field_validator("user_ids", "group_ids")
    @classmethod
    def _all_positive(cls, v: list[int]) -> list[int]:
        if any(i <= 0 for i in v):
            raise ValueError("ids must be positive integers")
        return v

    @field_validator("emails")
    @classmethod
    def _dedupe_emails(cls, v: list[str]) -> list[str]:
        # EmailLike already stripped and lowercased each one - the same
        # normalisation `utils.crypto.normalize_email` applies on write.
        return list(dict.fromkeys(v))


class PublicLinkOnCreate(APIBaseModel):
    """Optional inline public-link block for `POST /api/shares`."""

    password: str | None = Field(default=None, min_length=1, max_length=255)
    download_limit: int | None = Field(default=None, gt=0, le=100_000)
    notify_on_download: bool = False
    # A readable name for the link's address, as typed (see
    # `CreatePublicLinkRequest.slug`).
    slug: str | None = Field(default=None, max_length=200)


class CreateShareRequest(APIBaseModel):
    kind: ShareKind
    recipients: ShareRecipientsRequest
    # None = "never expires" (v1.1.4). Caller must pick this
    # explicitly - there's no default, so old clients that omit the
    # field still get the original 422 "field required" response.
    expires_at: datetime | None
    subject: str | None = Field(default=None, max_length=255)
    message: str | None = Field(default=None, max_length=4000)
    public_link: PublicLinkOnCreate | None = None
    # Whether to fan `share_created` notifications out to recipients
    # (direct user-recipients + active members of any group recipient).
    # `None` means "use the admin default kv `share.notify_recipients_default`";
    # `True`/`False` is an explicit override from the sender.
    notify_recipients: bool | None = None
    # v1.1.0 per-share download budget. None = unlimited. The counter
    # is shared across all recipients + sender + admins; first-come-
    # first-served. Mirrors the public_link.download_limit semantic.
    download_limit: int | None = Field(default=None, gt=0, le=100_000)
    # Whether `recipients.emails` are mailed the public link (v2.22.0). The
    # sender's choice, independent of `notify_recipients`, which covers account
    # recipients. False records the addresses and mails nobody - the sender
    # sends the link themselves. Optional, defaulting to what v2.21.0 did.
    email_external_link: bool = True
    # A preset expiry (v2.23.0): the share lives this long AFTER its files are
    # ready (downloadable), not after creation - a "1 hour" share holding a big
    # upload used to expire mid-transfer. Send `expires_at: null` with it; a
    # client that sends only `expires_at` keeps the exact-time behaviour.
    expires_in_sec: int | None = Field(default=None, gt=0, le=10 * 366 * 24 * 3600)

    @model_validator(mode="after")
    def _one_kind_of_expiry(self):
        if self.expires_in_sec is not None and self.expires_at is not None:
            raise ValueError(
                "Send either expires_at (an exact time) or expires_in_sec "
                "(counted from when the files are ready), not both."
            )
        return self

    @model_validator(mode="after")
    def _recipients_or_public_link(self):
        # Inbound (client → company) shares never carry recipients - the
        # audience (the whole company, and the clients of a group that shows its
        # members each other's uploads) is implicit - so the
        # rule below only applies to outbound shares.
        if self.kind == ShareKind.inbound:
            return self
        # Outbound: recipients are optional iff an inline public link is
        # attached - the link IS the access mechanism. Without either, the
        # share has no path to a consumer and shouldn't exist.
        # An email recipient counts here; that it also needs the link is the
        # router's EXTERNAL_RECIPIENT_NEEDS_LINK, which says so in words.
        if (
            not self.recipients.user_ids
            and not self.recipients.group_ids
            and not self.recipients.emails
            and self.public_link is None
        ):
            raise ValueError(
                "At least one user/group recipient is required, or an inline public link must be attached."
            )
        return self


class UpdateShareRequest(APIBaseModel):
    """Body for `PATCH /api/shares/{id}`. All fields optional - only
    the supplied ones change.

    For the download_limit field: None means "no change" (PATCH
    semantic). To clear the limit (= make unlimited), send
    `download_limit_clear: true` instead. Splitting the unset signal
    from the no-change signal keeps the JSON shape unambiguous.

    Same shape for expires_at: omitted = no change; supplying a
    datetime replaces; supplying `expires_at_clear=true` clears the
    field (share becomes never-expire). Supplying both is a 400.
    """

    expires_at: datetime | None = None
    expires_at_clear: bool = False
    download_limit: int | None = Field(default=None, gt=0, le=100_000)
    download_limit_clear: bool = False


class FilesAddedRequest(APIBaseModel):
    """Body for `POST /api/shares/{id}/files-added` - the owner's
    batch-complete signal after uploading more files into an active share.
    `file_ids` are the freshly-uploaded file ids; `notify` opts into
    re-notifying the share's recipients."""

    notify: bool = False
    file_ids: list[str] = Field(default_factory=list, max_length=1000)


class BulkExpireRequest(APIBaseModel):
    share_ids: list[str]


class BulkExpireFailure(APIBaseModel):
    id: str
    code: str
    message: str


class BulkExpireResponse(APIBaseModel):
    expired: list[str]
    failed: list[BulkExpireFailure]


class FileInShareResponse(APIBaseModel):
    id: str
    original_filename: str
    # The folder it was uploaded from, e.g. `Photos/2026`; null = top level.
    relative_dir: str | None = None
    mime_type: str
    size_bytes: int
    state: str
    created_at: datetime
    finalized_at: datetime | None
    sha256_hex: str | None
    # True when the file is larger than clamd can scan, so it was released
    # WITHOUT a real antivirus verdict (see config.AV_MAX_SCAN_BYTES). The
    # UI surfaces this as an explicit warning rather than implying `clean`.
    av_unscanned: bool = False
    # `pending_review` when the file was added to a share that had ALREADY been
    # approved, so it waits for its own decision before recipients can fetch it.
    # Defaults to `approved`, which is what every file on an ungated share is.
    approval_state: str = "approved"


class ShareRecipientRef(APIBaseModel):
    """Compact recipient display info, used to render group/filter UI
    without a second roundtrip per row."""

    kind: str  # 'user' or 'group'
    id: int
    label: str
    role: str | None = None  # populated for kind='user'


class GroupRecipientRef(APIBaseModel):
    id: int
    name: str


class InlinePublicLinkResult(APIBaseModel):
    """Returned only on `POST /api/shares` when `public_link` was set in the
    request. Not a one-time secret: the token is stored encrypted, and the
    owner and admins can read the URL again via
    `GET /api/shares/{id}/public-link`."""

    id: str
    url: str
    qr_svg: str | None = None
    named_url: str | None = None
    download_limit: int | None
    downloads_remaining: int | None
    notify_on_download: bool
    has_password: bool
    created_at: datetime


class PublicLinkSummary(APIBaseModel):
    """Existence and shape of a share's public link, WITHOUT the URL.

    A public link can be attached to a share that is awaiting approval; it is
    inert while pending and goes live the moment it is approved. Nothing in the
    share payload said so, and the link route is owner-or-admin, so an approver
    signed off on what looked like a named-recipient share and shipped a
    world-readable URL (audit 2026-07-30). Shown to the owner, admins and
    approvers - the URL itself stays owner-and-admin only."""

    has_password: bool
    download_limit: int | None
    downloads_remaining: int | None
    created_at: datetime


class ExternalRecipientStatus(APIBaseModel):
    email: str
    link_status: Literal["emailed", "pending", "not_sent", "not_requested"]
    emailed_at: datetime | None = None


class ShareResponse(APIBaseModel):
    id: str
    kind: ShareKind
    state: ShareState
    subject: str | None
    # Same display-fallback rule as ShareListItem.effective_subject -
    # subject if set, else first filename, else empty string.
    effective_subject: str = ""
    message: str | None
    created_at: datetime
    # None = never-expire share (v1.1.4). SPA renders this as "Never".
    expires_at: datetime | None
    created_by_id: int
    # Set while a preset expiry's clock has not started (files not ready yet);
    # `expires_at` is then null. See CreateShareRequest.expires_in_sec.
    expires_in_sec: int | None = None
    recipient_user_ids: list[int]
    # The people it was sent to, by name and role, for a viewer who may see the
    # full roster (the creator, an admin, whoever may decide it) - the viewers
    # the list routes already name them to. Empty for everyone else: a plain
    # recipient keeps their own id above and gets no roster.
    recipient_users: list[ShareRecipientRef] = []
    recipient_groups: list[GroupRecipientRef]
    files: list[FileInShareResponse]
    # v1.1.0 per-share download budget. Both null = unlimited.
    download_limit: int | None = None
    downloads_remaining: int | None = None
    # Populated only on creation when `public_link` was set in the
    # request body; the URL stays readable via GET /api/shares/{id}/public-link.
    public_link: InlinePublicLinkResult | None = None
    # Share-approval workflow (v1.24.0). `rejection_reason` is the approver's
    # note (set when state==rejected). `viewer_can_approve` is True when the
    # current viewer may approve/reject THIS share now (approver, pending, not
    # their own) - drives the Approve/Reject buttons.
    rejection_reason: str | None = None
    approval_decided_at: datetime | None = None
    viewer_can_approve: bool = False
    # Whether this viewer may fetch the share's bytes at all (the gate of the
    # download / preview / zip routes, `share.can_fetch_files`). The page hides
    # Download / Preview / ZIP when False: an approver with content review off
    # was offered every button and refused on each click.
    viewer_can_fetch_files: bool = True
    # Whether this viewer may move the expiry or the download limit
    # (`share.may_change_lifetime`) and may end the share now (`share.may_end`).
    # The page shows its controls by these: for a client's upload that is every
    # employee, and not the client who sent it.
    viewer_can_change_lifetime: bool = False
    viewer_can_end: bool = False
    # Set for the owner, admins and approvers when a public link is attached.
    public_link_summary: PublicLinkSummary | None = None
    # Digest of the file set + attached link, populated while pending. Echoed
    # back on approve so a share that changed under the approver is refused.
    content_fingerprint: str | None = None
    # File IDs appended to an already-approved share and still awaiting a
    # decision. Non-empty means the approvals view should offer this share even
    # though its state is `active`.
    files_awaiting_review: list[str] = []
    # Addresses with no account this share's public link was mailed to. Only
    # for a viewer who may see the full roster (admin, creator, approver - the
    # approver must see that it leaves the organisation); empty for everyone
    # else, like the co-recipients the RosterVisibility projection hides.
    external_recipients: list[str] = []
    # Whether the sender ASKED for the link to be mailed to those addresses -
    # the choice at create time, not whether it went out (that is
    # `external_recipient_status`). Same visibility as `external_recipients`;
    # False otherwise.
    external_recipients_emailed: bool = False
    # Per address, whether the link mail went out: `link_status` is `emailed`,
    # `pending` (goes out with the announcement, once the files are ready),
    # `not_sent` (it did not, and will not by itself) or `not_requested` (the
    # sender sends the link themselves). Same visibility as
    # `external_recipients`.
    external_recipient_status: list[ExternalRecipientStatus] = []


class ApproveShareRequest(APIBaseModel):
    """Body for `POST /api/shares/{id}/approve`.

    `content_fingerprint` is REQUIRED. It was optional for one release so
    API-token clients that predated it kept working, but an integrity check the
    caller may omit is not an integrity check - and the party who benefits from
    omitting it is the one under review. Clients must read the digest from the
    share detail response and echo it back."""

    # `pattern` is not cosmetic: without it a non-ASCII value reached
    # `secrets.compare_digest`, which raises TypeError on non-ASCII str
    # operands - a 500 from the one route whose entire job is to answer 409
    # CONTENT_CHANGED. The value is a sha256 hexdigest slice, so hex-only
    # costs nothing.
    content_fingerprint: str = Field(..., min_length=1, max_length=64, pattern=r"^[0-9a-fA-F]{1,64}$")


class DecideAddedFilesRequest(APIBaseModel):
    """Body for `POST /api/shares/{id}/added-files/decide` - the decision on
    files appended to an already-approved share."""

    approve: bool
    content_fingerprint: str = Field(..., min_length=1, max_length=64, pattern=r"^[0-9a-fA-F]{1,64}$")
    reason: str | None = Field(default=None, max_length=1000)


class RejectShareRequest(APIBaseModel):
    """Body for `POST /api/shares/{id}/reject` - optional reason shown to the
    sender."""

    reason: str | None = Field(default=None, max_length=1000)


class ShareSenderRef(APIBaseModel):
    id: int
    display_name: str
    email: str


class ShareListItem(APIBaseModel):
    id: str
    kind: ShareKind
    state: ShareState
    subject: str | None
    # Display fallback: subject if set, else first file's filename,
    # else empty string (frontend localises to "(no subject)").
    # Computed server-side so the rule lives in one place - the
    # list endpoint doesn't expose filenames otherwise.
    effective_subject: str = ""
    created_at: datetime
    expires_at: datetime | None
    # See ShareResponse.expires_in_sec.
    expires_in_sec: int | None = None
    created_by_id: int
    file_count: int
    total_size_bytes: int
    # v1.1.0 per-share download budget. Both null = unlimited.
    download_limit: int | None = None
    downloads_remaining: int | None = None
    # Post-Phase 10: extra rendering data so the SPA can sort, filter,
    # and group without follow-up requests.
    recipients: list[ShareRecipientRef] = Field(default_factory=list)
    sender: ShareSenderRef | None = None


class ShareListResponse(APIBaseModel):
    items: list[ShareListItem]
    total: int = 0
    page: int = 1
    page_size: int = 50
