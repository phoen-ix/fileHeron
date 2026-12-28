/* TypeScript shapes mirroring the FastAPI Pydantic schemas. Hand-written
 * (not generated) - small surface, one place to update when the API shape
 * shifts. */

export type Locale = 'en' | 'de';
/** "Sie" or "du" where a language has both; null = as the instance says. */
export type Formality = 'formal' | 'informal';
export type UserRole = 'admin' | 'employee' | 'client';
/** v1.15.0: how the admin sidebar's collapsible categories behave. */
export type AdminNavCollapseMode = 'expanded' | 'accordion' | 'manual';

export interface MeResponse {
  id: number;
  email: string;
  display_name: string;
  role: UserRole;
  locale: Locale;
  /** The person's own choice of form of address; null or absent = the
   *  instance's default (`formality_default` in the public config). */
  formality?: Formality | null;
  email_verified: boolean;
  is_disabled: boolean;
  created_at: string;
  last_login_at: string | null;
  quota_bytes: number | null;
  /** Post-Phase 10: derived from the public-link policy. SPA hides
   * the inline-create toggle in /share/new when False. */
  can_create_public_link: boolean;
  /** v2.21.0: the compose form may offer "send a download link to <address>"
   *  for an address with no account (instance switch + public-link policy +
   *  staff). */
  can_share_external: boolean;
  /** v2.21.0: the compose form also asks whether to invite that address as a
   *  client account. */
  offer_invite_on_external: boolean;
  /** Post-Phase 10: per-user post-login destination. Route name like
   * `outbox`, `inbox`, etc. or null = use system default. */
  default_landing_page: string | null;
  /** Post-Phase 10: global flag from app_settings. When False, the
   * home page is hidden from the picker, the brand mark in
   * AppHeader is plain text, and `/` redirects forward. */
  home_page_enabled: boolean;
  /** Post-Phase 10: True when the active 2FA policy applies to this
   * user and they haven't enabled TOTP yet. The router guard reads
   * this and bounces every navigation to /account/2fa/forced until
   * the user finishes setup (then it flips false on the next /me
   * fetch). */
  requires_2fa: boolean;
  /** Post-Phase 10: default state of the per-share "Notify recipient(s)"
   * checkbox on the create-share form. Sourced from the kv
   * `share.notify_recipients_default` (admin-editable). */
  share_notify_recipients_default: boolean;
  /** Days the company keeps what a client sends (0 = until someone ends it).
   *  A client's upload form states it; absent from a server before v2.41.0. */
  client_upload_retention_days?: number;
  /** v1.13.0: whether self-service email change is enabled
   * (`email_change.self_service`). The Account page hides the
   * "Change email" block when false. */
  can_change_own_email: boolean;
  /** v1.23.0: global in-browser-preview switch (`file_preview.enabled`,
   * admin-set, default true). When false the SPA hides every Preview
   * button; the preview endpoints also refuse server-side. */
  file_preview_enabled: boolean;
  /** v1.24.0: true when the share-approval workflow is on AND this user is in
   * the approver set. Drives the Approvals nav entry + approve/reject UI. */
  can_approve_shares: boolean;
  /** v1.15.0: per-admin collapsible-sidebar mode. null = system default
   * (accordion). Only meaningful for admins. */
  admin_nav_collapse_mode: AdminNavCollapseMode | null;
  /** v1.15.0: open sidebar category keys, synced across devices. null =
   * never set (client uses the mode's default); [] = all collapsed. */
  admin_nav_open_categories: string[] | null;
  /** v2.24.0: the Secrets feature is on (anyone may RECEIVE one). */
  secrets_enabled: boolean;
  /** v2.24.0: this user may send a secret (the send policy). */
  can_send_secrets: boolean;
  /** v2.24.0: ...and to an email address or as a link (the external policy;
   *  never a client). */
  can_send_secrets_external: boolean;
  /** v2.24.0: the admin's ceilings, for the compose form. null while off. */
  secret_limits: SecretLimitsResponse | null;
}

export interface SecretLimitsResponse {
  max_views: number;
  max_expiry_days: number;
  max_lifetime_days: number;
  passphrase_failure_mode: string;
  passphrase_max_failures: number;
}

export interface ShareDefaultsResponse {
  notify_recipients_default: boolean;
}

export interface UpdateShareDefaultsRequest {
  notify_recipients_default: boolean;
}

export interface FilePreviewSettingsResponse {
  enabled: boolean;
}

export interface UpdateFilePreviewSettingsRequest {
  enabled: boolean;
}

export type ApproverMode = 'admins_only' | 'employees_admins';
export type ApprovalScope = 'outbound' | 'all' | 'outbound_to_clients';

export interface ApproverUserRef {
  id: number;
  display_name: string;
  email: string;
  role: string;
}

export interface ApproverGroupRef {
  id: number;
  name: string;
}

export interface ShareApprovalSettingsResponse {
  enabled: boolean;
  approver_mode: ApproverMode;
  approver_user_ids: number[];
  approver_group_ids: number[];
  approver_users: ApproverUserRef[];
  approver_groups: ApproverGroupRef[];
  scope: ApprovalScope;
  exempt_approvers: boolean;
  allow_content_review: boolean;
  /** True when the saved policy can never queue anything - "every employee may
   *  approve" plus "approvers' own shares are exempt" cancel out. New saves are
   *  refused; this flags instances stored before the check existed. */
  is_inert?: boolean;
}

export interface UpdateShareApprovalSettingsRequest {
  enabled: boolean;
  approver_mode: ApproverMode;
  approver_user_ids: number[];
  approver_group_ids: number[];
  scope: ApprovalScope;
  exempt_approvers: boolean;
  allow_content_review: boolean;
}

export interface LoginResponse {
  access_token: string;
  expires_in_seconds: number;
}

export interface RefreshResponse {
  access_token: string;
  expires_in_seconds: number;
}

export interface ApiErrorEnvelope {
  error: string;
  code: string;
  details?: Record<string, unknown>;
  request_id?: string;
}

/* 2FA */

export interface TotpSetupResponse {
  secret_b32: string;
  otpauth_uri: string;
  qr_svg: string;
}

export interface TotpStatusResponse {
  enabled: boolean;
  enabled_at: string | null;
  recovery_codes_remaining: number;
}

export interface RecoveryCodesResponse {
  recovery_codes: string[];
}

/* Sessions */

export interface SessionRecord {
  id: number;
  created_at: string;
  last_used_at: string | null;
  expires_at: string;
  created_ip: string | null;
  created_ua: string | null;
  is_current: boolean;
}

export interface SessionListResponse {
  items: SessionRecord[];
}

export interface AdminSessionRow {
  id: number;
  user_id: number;
  user_display_name: string | null;
  user_email: string | null;
  created_at: string;
  last_used_at: string | null;
  expires_at: string;
  revoked_at: string | null;
  created_ip: string | null;
  created_ua: string | null;
  is_active: boolean;
}

export interface AdminSessionListResponse {
  items: AdminSessionRow[];
  total: number;
  page: number;
  page_size: number;
}

/* User search (Phase 4 recipient picker) */

export interface UserSearchItem {
  user_id: number;
  display_name: string;
  email: string;
  role: UserRole;
}

export interface UserSearchResponse {
  items: UserSearchItem[];
}

/* Groups (Phase 4) */

export interface GroupResponse {
  id: number;
  name: string;
  description: string | null;
  /** Whether the group's clients see each other's uploads. Off unless an
   *  admin turns it on. */
  members_see_uploads: boolean;
  created_at: string;
  created_by_id: number;
  /** null to a client: a group's size is not theirs to know. */
  member_count: number | null;
}

export interface GroupMemberItem {
  user_id: number;
  display_name: string;
  email: string;
  role: UserRole;
  joined_at: string;
}

export interface GroupDetailResponse extends GroupResponse {
  members: GroupMemberItem[];
}

export interface GroupListResponse {
  items: GroupResponse[];
}

export interface CreateGroupRequest {
  name: string;
  description?: string | null;
  members_see_uploads?: boolean;
}

export interface UpdateGroupRequest {
  name?: string;
  description?: string | null;
  members_see_uploads?: boolean;
}

/* Shares */

export type ShareKind = 'outbound' | 'inbound';
export type ShareState = 'active' | 'expired' | 'revoked' | 'deleted' | 'failed' | 'pending_approval' | 'rejected';
// Mirrors backend app/models/file.py::FileState.
export type FileState = 'uploading' | 'ready_unscanned' | 'clean' | 'infected' | 'deleted';

export interface FileInShareResponse {
  id: string;
  original_filename: string;
  /** The folder the file was uploaded from, e.g. 'Photos/2026'; null/absent = top level. */
  relative_dir?: string | null;
  mime_type: string;
  size_bytes: number;
  state: FileState;
  created_at: string;
  finalized_at: string | null;
  sha256_hex: string | null;
  /* True when the file is too large for clamd to scan, so it was released
   * without a real antivirus verdict. `state` is still 'clean' (it is
   * downloadable); this is what distinguishes "scanned and clean" from
   * "never scanned". Surface it, don't imply safety. */
  av_unscanned?: boolean;
  /** 'pending_review' when this file was added to a share that had ALREADY been
   *  approved, so it waits for its own four-eyes decision before recipients can
   *  fetch it. Only the owner and approvers ever see such a row. */
  approval_state?: 'approved' | 'pending_review';
}

export interface GroupRecipientRef {
  id: number;
  name: string;
}

export interface InlinePublicLinkResult {
  id: string;
  url: string;
  qr_svg?: string | null;
  /** The readable address, when the link was given a name. */
  named_url?: string | null;
  download_limit: number | null;
  downloads_remaining: number | null;
  notify_on_download: boolean;
  has_password: boolean;
  created_at: string;
}

export interface ShareResponse {
  id: string;
  kind: ShareKind;
  state: ShareState;
  subject: string | null;
  /** Display fallback: subject if set, else first file's filename,
   *  else "" (frontend localises to "(no subject)"). */
  effective_subject: string;
  message: string | null;
  created_at: string;
  /** ISO datetime, or null = never-expire (v1.1.4). SPA renders null
   *  as "Never" via formatExpiryInSiteTime - unless expires_in_sec is set. */
  expires_at: string | null;
  /** A preset expiry whose clock starts when the files are ready (v2.23.0);
   *  expires_at is null until then. */
  expires_in_sec?: number | null;
  created_by_id: number;
  recipient_user_ids: number[];
  /** The people it was sent to, by name and role - only for a viewer who may
   *  see the full roster (creator, admin, approver); empty for everyone else. */
  recipient_users?: ShareRecipientRef[];
  recipient_groups: GroupRecipientRef[];
  files: FileInShareResponse[];
  /** v1.1.0 per-share download budget. Both null = unlimited. */
  download_limit: number | null;
  downloads_remaining: number | null;
  /** Populated only when `public_link` was set in the create request. */
  public_link?: InlinePublicLinkResult | null;
  /** v1.24.0 share-approval. `rejection_reason` set when state==='rejected';
   *  `viewer_can_approve` true when the current viewer may approve/reject this
   *  pending share now (approver, not their own). */
  rejection_reason?: string | null;
  approval_decided_at?: string | null;
  viewer_can_approve?: boolean;
  /** Whether the byte routes serve this viewer at all (`share.can_fetch_files`):
   *  false for an approver while "approvers may open files" is off. Gates the
   *  page's Download / Preview / ZIP. */
  viewer_can_fetch_files?: boolean;
  /** May this viewer move the expiry / download limit, and end the share now?
   *  For a client's upload that is every employee and admin; the client may
   *  only end it. Absent from a server before v2.41.0 (owner or admin then). */
  viewer_can_change_lifetime?: boolean;
  viewer_can_end?: boolean;
  /** Set for the owner, admins and approvers when a public link is attached.
   *  Never carries the URL - it exists so an approver can see that approving
   *  this share also publishes a world-readable link. */
  public_link_summary?: PublicLinkSummary | null;
  /** Digest of the reviewed file set + attached link. Present while pending,
   *  and also on an ACTIVE share carrying files that still await review.
   *  Echoed back on approve; a stale value is refused with 409. */
  content_fingerprint?: string | null;
  /** File IDs appended to an already-approved share and still awaiting a
   *  decision. Non-empty means this active share needs an approver's attention. */
  files_awaiting_review?: string[];
  /** Addresses with no account that were mailed the public link. Only for a
   *  viewer who may see the full roster; empty for everyone else. */
  external_recipients?: string[];
  /** Whether those addresses are mailed the link - the sender's choice. */
  external_recipients_emailed?: boolean;
  /** Per address, whether the link mail went out (B3-10): `emailed`, `pending`
   *  (goes out with the announcement), `not_sent` (it did not, and will not by
   *  itself) or `not_requested` (the sender sends the link themselves). */
  external_recipient_status?: ExternalRecipientStatus[];
}

export interface ExternalRecipientStatus {
  email: string;
  link_status: 'emailed' | 'pending' | 'not_sent' | 'not_requested';
  emailed_at?: string | null;
}

export interface PublicLinkSummary {
  has_password: boolean;
  download_limit: number | null;
  downloads_remaining: number | null;
  created_at: string;
}

export interface ShareRecipientsRequest {
  user_ids: number[];
  group_ids: number[];
  /** Addresses with no account; mailed the share's public link (v2.21.0). */
  emails?: string[];
}

export interface PublicLinkOnCreate {
  password?: string | null;
  download_limit?: number | null;
  notify_on_download?: boolean;
  /** A readable name for the link's address, as typed. */
  slug?: string | null;
}

export interface UpdateShareRequest {
  /** Omit = no change; ISO datetime = replace. Mutually exclusive with
   *  expires_at_clear. */
  expires_at?: string;
  /** Send true to clear the expiry (share becomes never-expire, v1.1.4).
   *  Mutually exclusive with expires_at - sending both is a 400. */
  expires_at_clear?: boolean;
  /** Omit = no change; a positive integer replaces the per-share download
   *  budget. Mutually exclusive with download_limit_clear. */
  download_limit?: number | null;
  /** Send true to clear the limit (downloads become unlimited). */
  download_limit_clear?: boolean;
}

/* Admin public-link policy (post-Phase 10) */

export type PublicLinkPolicyMode = TokenPolicyMode;

export interface PublicLinkAllowedUserItem {
  id: number;
  display_name: string;
  email: string;
  role: UserRole;
}

export interface PublicLinkAllowedGroupItem {
  id: number;
  name: string;
}

export interface PublicLinkPolicyResponse {
  mode: PublicLinkPolicyMode;
  allowed_user_ids: number[];
  allowed_group_ids: number[];
  allowed_users: PublicLinkAllowedUserItem[];
  allowed_groups: PublicLinkAllowedGroupItem[];
  external_recipients_enabled: boolean;
  external_recipients_offer_invite: boolean;
}

export interface UpdatePublicLinkPolicyRequest {
  mode: PublicLinkPolicyMode;
  allowed_user_ids: number[];
  allowed_group_ids: number[];
  /** Omitted = leave unchanged. */
  external_recipients_enabled?: boolean;
  external_recipients_offer_invite?: boolean;
}

/* Public links (Phase 5) */

export interface PublicLinkResponse {
  id: string;
  /** Decrypted public URL for owner display. Null on legacy rows
   *  written before the encrypted-token column shipped. */
  url: string | null;
  /** Inline SVG QR of the public URL. Null when there's no URL to encode. */
  qr_svg?: string | null;
  download_limit: number | null;
  downloads_remaining: number | null;
  /** How often the link was downloaded, with or without a limit (a server
   *  before v2.42.0 does not count). */
  download_count?: number;
  /** The readable name its sender gave it, and the address that carries it. */
  slug?: string | null;
  named_url?: string | null;
  notify_on_download: boolean;
  has_password: boolean;
  locked_until: string | null;
  revoked_at: string | null;
  created_at: string;
}

/** The reply to creating a link (its URL stays readable afterwards through
 *  PublicLinkResponse.url). Deliberately NOT an extension of
 *  PublicLinkResponse: the backend model is standalone and carries neither
 *  `locked_until` nor `revoked_at` (a brand-new link has neither). */
export interface CreatePublicLinkResponse {
  id: string;
  /** Always set on create, unlike the nullable url on PublicLinkResponse. */
  url: string;
  qr_svg?: string | null;
  named_url?: string | null;
  download_limit: number | null;
  downloads_remaining: number | null;
  notify_on_download: boolean;
  has_password: boolean;
  created_at: string;
}

/** PATCH /api/shares/{id}/public-link: `download_limit` null = no change. */
export interface UpdatePublicLinkRequest {
  download_limit?: number | null;
  download_limit_clear?: boolean;
  /** A readable name for the address; `slug_clear` takes it away. */
  slug?: string | null;
  slug_clear?: boolean;
}

export interface CreatePublicLinkRequest {
  password?: string | null;
  download_limit?: number | null;
  notify_on_download?: boolean;
  slug?: string | null;
}

export interface PublicShareFile {
  id: string;
  original_filename: string;
  /** The folder the file was uploaded from, e.g. 'Photos/2026'; null/absent = top level. */
  relative_dir?: string | null;
  mime_type: string;
  size_bytes: number;
  state: FileState;
  /* True when the file is too large for clamd to scan, so it was released
   * without a real antivirus verdict. `state` is still 'clean' (it is
   * downloadable); this is what distinguishes "scanned and clean" from
   * "never scanned". Surface it, don't imply safety. */
  av_unscanned?: boolean;
}

/** POST /api/public/{token}/download-ticket: the URL a Download click opens. */
export interface PublicDownloadTicketResponse {
  url: string;
}

export interface PublicShareResponse {
  share_id: string;
  subject: string | null;
  message: string | null;
  /** ISO datetime, or null = never-expire (v1.1.4) - unless expires_in_sec is
   *  set, in which case the clock simply has not started yet. */
  expires_at: string | null;
  /** A preset expiry that starts when the files are ready (v2.23.0). */
  expires_in_sec?: number | null;
  requires_password: boolean;
  unlocked: boolean;
  downloads_remaining: number | null;
  /** v1.23.0: global in-browser-preview switch. Gates the Preview buttons
   * in the anonymous /d/{token} view (the endpoint enforces it too). */
  preview_enabled: boolean;
  files: PublicShareFile[];
}

/* Notifications + preferences (Phase 6a/6b) */

export type NotificationCategory =
  | 'share_created'
  | 'share_files_added'
  | 'share_expiring'
  | 'share_pending_approval'
  | 'share_approved'
  | 'share_rejected'
  | 'public_link_downloaded'
  | 'account_created'
  | 'reset_password'
  | 'login_alert'
  | 'oidc_linked'
  | 'file_quarantined'
  | 'file_quarantine_released'
  | 'file_quarantine_purged'
  | 'session_evicted'
  | 'ops_alert'
  | 'release_available'
  | 'inbound_message'
  | 'server_error'
  | 'secret_received'
  | 'secret_viewed'
  | 'secret_ended'
  | 'secret_requested'
  | 'secret_request_update';

export type NotificationChannel = 'off' | 'email' | 'in_app' | 'both';

export interface PreferenceItem {
  category: NotificationCategory;
  channel: NotificationChannel;
  locked: boolean;
  /** False for operational alerts: changeable on this page, but never by a
   *  one-tap unsubscribe from an email. Distinct from `locked` (read-only). */
  one_click: boolean;
  /** Set on an item of a category chosen per topic - an operational alert's
   *  reason: which one, and the heading it is listed under. Its key in an
   *  update is `<category>:<topic>` (utils/notificationPrefs.preferenceKey). */
  topic?: string | null;
  group?: string | null;
}

export interface PreferencesResponse {
  items: PreferenceItem[];
}

export interface SubscriptionContextResponse {
  display_name: string;
  items: PreferenceItem[];
}

export interface UnsubscribeResponse {
  items: PreferenceItem[];
  category: string;
  previous_channel: NotificationChannel;
}

export interface NotificationItem {
  id: number;
  category: NotificationCategory;
  payload: Record<string, unknown>;
  link_url: string | null;
  created_at: string;
  read_at: string | null;
}

export interface NotificationListResponse {
  items: NotificationItem[];
  unread_count: number;
  page: number;
  page_size: number;
  total: number;
}

export interface MarkReadResponse {
  ok: boolean;
  unread_count: number;
}

/* Admin (Phase 6b) */

export interface AdminUserItem {
  id: number;
  display_name: string;
  email: string;
  role: UserRole;
  is_disabled: boolean;
  /** Post-Phase 10: computed live from the 2FA policy + user's TOTP
   * state. Was a static column (`requires_2fa_setup`) before the
   * column was dropped because it wasn't kept consistent. */
  requires_2fa: boolean;
  quota_bytes: number | null;
  /** Live Redis quota counter - kept honest by the hourly
   * `quota_reconcile` cron. Useful for spotting who's eating disk on
   * the /admin/users list without drilling into file history. */
  storage_used_bytes: number;
  created_at: string;
  last_login_at: string | null;
  has_2fa: boolean;
  /** v1.13.0: drives the "verification pending" pill on the detail page. */
  email_verified: boolean;
  /** Set only while a login lockout is in force: the "Locked until" pill and
   * the Unlock now button. */
  locked_until: string | null;
}

export interface AdminUserListResponse {
  items: AdminUserItem[];
  total: number;
  page: number;
  page_size: number;
}

/* Admin pending-invites views (post-Phase 10). */

/** v1.1.5: 'revoked' dropped - admin delete is now a hard delete. */
export type AdminInviteState = 'pending' | 'expired';

export interface AdminInviteItem {
  id: number;
  email: string;
  target_role: UserRole;
  state: AdminInviteState;
  invited_by_id: number | null;
  invited_by_display_name: string | null;
  initial_group_ids: number[] | null;
  created_at: string;
  expires_at: string;
}

export interface AdminInviteListResponse {
  items: AdminInviteItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface ActivateInviteRequest {
  display_name?: string;
  locale?: Locale;
}

/** The new account, and the one-time link with which its owner sets a
 * password: an activated account has none. */
export interface ActivatedInviteResponse extends AdminUserItem {
  set_password_url: string;
  set_password_expires_at: string;
}

export interface RegenerateInviteResponse {
  token: string;
  url: string;
  expires_at: string;
}

export interface ResendInviteResponse {
  ok: boolean;
  expires_at: string;
}

export interface UpdateUserRequest {
  display_name?: string;
  role?: UserRole;
  quota_bytes?: number | null;
  is_disabled?: boolean;
}

/** Admin creates a user directly (no invite, email pre-verified, set password). */
export interface CreateUserRequest {
  email: string;
  display_name: string;
  password: string;
  target_role: UserRole;
  initial_group_ids?: number[];
}

export interface ForcePasswordResetResponse {
  plaintext_token: string;
  /** The link to hand over: the reset page with the token in it. */
  reset_url: string;
  expires_at: string;
}

/* Email change (v1.13.0). */

export type EmailChangeVerificationMode = 'immediate' | 'verify_new' | 'verify_both';
export type EmailChangeOidcMode = 'reset_setpw' | 'reset_only' | 'keep';

export interface AdminChangeEmailRequest {
  new_email: string;
  skip_verification?: boolean;
}

export interface AdminChangeEmailResponse {
  applied: boolean;
  mode: string;
  oidc_reset: boolean;
  set_password_token_issued: boolean;
  confirm_url: string | null;
  old_confirm_url: string | null;
  user: AdminUserItem;
}

export interface EmailChangePolicyResponse {
  verification_mode: EmailChangeVerificationMode;
  self_service: boolean;
  oidc_mode: EmailChangeOidcMode;
}

export interface UpdateEmailChangePolicyRequest {
  verification_mode: EmailChangeVerificationMode;
  self_service: boolean;
  oidc_mode: EmailChangeOidcMode;
}

export interface ErasePreflight {
  user_id: number;
  display_name: string;
  email: string;
  role: string;
  is_already_erased: boolean;
  files_to_delete: number;
  bytes_to_delete: number;
  shares_created: number;
  shares_received_to_anonymize: number;
  /** v2.24.0: secrets they sent, deleted outright. */
  secrets_to_delete: number;
}

export interface EraseUserResponse {
  user_id: number;
  deleted_files: number;
  deleted_bytes: number;
  erased_at: string;
  /** Audit row the receipt PDF is generated from. */
  audit_id: number | null;
  pii_purged: Record<string, number>;
}

export interface AdminAuditRow {
  id: number;
  event_type: string;
  actor_user_id: number | null;
  /** Hydrated server-side. Null for system / anonymous events
   *  AND for actors whose accounts were erased. */
  actor_display_name: string | null;
  actor_email: string | null;
  target_type: string | null;
  target_id: string | null;
  request_id: string | null;
  ip: string | null;
  extra: Record<string, unknown> | null;
  created_at: string;
}

export interface AdminAuditResponse {
  items: AdminAuditRow[];
  total: number;
  page: number;
  page_size: number;
  /** Opaque cursor for the next-older page; null on the last page. */
  next_cursor: string | null;
}

/** The newest settings changes - the Overview's "Recently changed" panel. */
export interface AdminSettingsChangesResponse {
  items: AdminAuditRow[];
}

/* Admin analytics dashboard (v1.18.0). */
export interface AnalyticsDayPoint {
  date: string;
  count: number;
}
export interface AnalyticsStoragePoint {
  date: string;
  storage_bytes: number;
  files_clean: number;
  files_infected: number;
  files_total: number;
}
export interface AnalyticsTopUploader {
  user_id: number;
  display_name: string;
  email: string;
  bytes: number;
}
export interface AnalyticsTopShare {
  share_id: string;
  subject: string | null;
  downloads: number;
}
export interface AnalyticsQuotaWarning {
  user_id: number;
  display_name: string;
  email: string;
  used_bytes: number;
  quota_bytes: number;
  pct: number;
}
export interface AnalyticsResponse {
  days: number;
  range: { from: string; to: string };
  storage_trend: AnalyticsStoragePoint[];
  storage_as_of: string | null;
  shares_created: AnalyticsDayPoint[];
  downloads: AnalyticsDayPoint[];
  av_quarantines: AnalyticsDayPoint[];
  file_states: Record<string, number>;
  top_uploaders: AnalyticsTopUploader[];
  top_shares: AnalyticsTopShare[];
  quota_warnings: AnalyticsQuotaWarning[];
}

/* Outbound webhooks (v1.19.0). */
export interface WebhookItem {
  id: number;
  name: string;
  url: string;
  event_types: string[];
  active: boolean;
  secret_set: boolean;
  created_at: string;
}
export interface WebhookCreateResponse extends WebhookItem {
  /** Plaintext signing secret - returned only on create / rotate. */
  secret: string;
}
export interface WebhookDeliveryItem {
  id: number;
  event_type: string;
  status: 'pending' | 'sent' | 'failed';
  response_code: number | null;
  attempts: number;
  error: string | null;
  created_at: string;
  delivered_at: string | null;
}

/* Mail log (v1.11.0) - outbound email send log. */
export interface AdminMailRow {
  id: number;
  created_at: string;
  recipient_email: string;
  recipient_user_id: number | null;
  /** Hydrated server-side; null for non-users / erased recipients. */
  recipient_display_name: string | null;
  category: string | null;
  template_slug: string | null;
  via: string;
  status: string;
  subject: string;
  /** True when auth-link tokens were redacted at rest → resend disabled. */
  masked: boolean;
  attempts: number;
  smtp_code: number | null;
  error_class: string | null;
  can_resend: boolean;
}

export interface AdminMailDetail extends AdminMailRow {
  body_text: string | null;
  body_html: string | null;
  error_message: string | null;
  source_log_id: number | null;
}

export interface AdminMailListResponse {
  items: AdminMailRow[];
  total: number;
  page: number;
  page_size: number;
  next_cursor: string | null;
}

export interface AdminErrorRow {
  id: number;
  created_at: string;
  source: string;
  status_code: number;
  code: string;
  exception_type: string | null;
  message: string | null;
  method: string | null;
  path: string | null;
  job_name: string | null;
  ip: string | null;
  request_id: string | null;
  user_id: number | null;
  auth_via: string | null;
  signature: string;
  /** True when an alert email actually went out for this row. */
  alerted: boolean;
}

export interface AdminErrorListResponse {
  items: AdminErrorRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface AdminMailResendResponse {
  ok: boolean;
  new_log_id: number;
}

export interface ShareRecipientRef {
  kind: 'user' | 'group' | 'company';
  id: number;
  label: string;
  role?: string | null;
}

export interface ShareSenderRef {
  id: number;
  display_name: string;
  email: string;
}

export interface ShareListItem {
  id: string;
  kind: ShareKind;
  state: ShareState;
  subject: string | null;
  /** Display fallback: subject if set, else first file's filename,
   *  else "" (frontend localises to "(no subject)"). */
  effective_subject: string;
  created_at: string;
  /** ISO datetime, or null = never-expire (v1.1.4). */
  expires_at: string | null;
  /** See ShareResponse.expires_in_sec. */
  expires_in_sec?: number | null;
  created_by_id: number;
  file_count: number;
  total_size_bytes: number;
  /** v1.1.0 per-share download budget. Both null = unlimited. */
  download_limit: number | null;
  downloads_remaining: number | null;
  recipients: ShareRecipientRef[];
  sender: ShareSenderRef | null;
}

export interface ShareListResponse {
  items: ShareListItem[];
  total: number;
  page: number;
  page_size: number;
}

/* Uploads */

export interface UploadInitResponse {
  file_id: string;
  tus_endpoint: string;
  upload_metadata_header: string;
  expires_at: string;
}

export interface DirectUploadResponse {
  file_id: string;
  size_bytes: number;
  sha256_hex: string | null;
}

/* API tokens */

export interface ApiTokenListItem {
  id: number;
  name: string;
  last4: string;
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  /** null = unrestricted (full access); else the granted scope names. */
  scopes: string[] | null;
  /** An admin switched it off; it is refused until an admin reactivates it. */
  disabled: boolean;
}

export interface ApiTokenListResponse {
  items: ApiTokenListItem[];
  /** Post-Phase 10: false → SPA hides the create form. */
  can_create: boolean;
}

export interface CreateApiTokenResponse {
  id: number;
  name: string;
  last4: string;
  plaintext_token: string;
  created_at: string;
  expires_at: string | null;
  scopes: string[] | null;
  owner_user_id?: number;
  owner_display_name?: string;
}

/* Admin API tokens (post-Phase 10) */

export type TokenPolicyMode = 'everyone' | 'employees_admins' | 'admins_only';

export type TokenStatus = 'active' | 'disabled' | 'revoked' | 'expired';

export interface AllowedUserItem {
  id: number;
  display_name: string;
  email: string;
  role: UserRole;
}

export interface AllowedGroupItem {
  id: number;
  name: string;
}

export interface TokenPolicyResponse {
  mode: TokenPolicyMode;
  allowed_user_ids: number[];
  allowed_group_ids: number[];
  allowed_users: AllowedUserItem[];
  allowed_groups: AllowedGroupItem[];
}

export interface UpdateTokenPolicyRequest {
  mode: TokenPolicyMode;
  allowed_user_ids: number[];
  allowed_group_ids: number[];
}

export interface AdminApiTokenItem {
  id: number;
  name: string;
  last4: string;
  owner_user_id: number;
  owner_display_name: string;
  owner_email: string;
  owner_role: UserRole;
  status: TokenStatus;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
  disabled_at: string | null;
  expires_at: string | null;
  scopes: string[] | null;
}

export interface AdminApiTokenListResponse {
  items: AdminApiTokenItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface AdminCreateApiTokenRequest {
  target_user_id: number;
  name: string;
  expires_at?: string | null;
  scopes?: string[] | null;
  /** The acting ADMIN's own password, re-confirmed. This route mints a token
   *  for any user, so it needs the same gate as self-service creation - and
   *  more so: it is the one a stolen admin session would reach for. */
  password: string;
}

/* Admin file history (post-Phase 10) */

export interface FileUploaderRef {
  id: number;
  display_name: string;
  email: string;
  role: UserRole;
}

/** Who a file's share went to: the first person, the first group, how many
 * more. `utils/recipientsLine.ts` words it. */
export interface FileRecipientsBrief {
  user_name: string | null;
  user_role: UserRole | null;
  group_name: string | null;
  more: number;
}

export interface AdminFileItem {
  file_id: string;
  filename: string;
  /** The folder the file was uploaded from, e.g. 'Photos/2026'; null/absent = top level. */
  relative_dir?: string | null;
  size_bytes: number;
  state: FileState;
  share_id: string;
  share_subject: string | null;
  share_state: ShareState;
  uploader: FileUploaderRef;
  recipients: FileRecipientsBrief;
  /** The same as one English line, for readers of the API; pages show `recipients`. */
  recipients_summary: string;
  uploaded_at: string;
  last_downloaded_at: string | null;
  download_count: number;
  /** Bytes still on disk + counting quota, but the parent share is
   * revoked/deleted - reclaimable to free the uploader's quota. */
  is_orphaned: boolean;
}

export interface AdminFileListResponse {
  items: AdminFileItem[];
  total: number;
  page: number;
  page_size: number;
}

/* Admin email/SMTP settings (post-Phase 10) */

export type SmtpTlsMode = 'implicit' | 'starttls' | 'none';

export interface EmailSettingsResponse {
  host: string;
  port: number;
  user: string;
  is_password_set: boolean;
  from_email: string;
  from_name: string;
  tls_mode: SmtpTlsMode;
  /** EHLO/HELO name; '' = the domain of from_email is used. */
  helo_hostname: string;
  is_configured: boolean;
  has_db_overrides: boolean;
}

export interface UpdateEmailSettingsRequest {
  host?: string;
  port?: number;
  user?: string;
  /** null = leave alone; '' = clear; other = replace. */
  password?: string | null;
  from_email?: string;
  from_name?: string;
  tls_mode?: SmtpTlsMode;
  /** '' = clear (fall back to env, then the From domain); other = replace. */
  helo_hostname?: string;
}

export interface TestEmailRequest {
  to: string;
  override?: UpdateEmailSettingsRequest;
  /** The admin's OWN password, re-confirmed. Required only when the test would
   *  send the STORED mail secret to a server other than the saved one; the
   *  backend answers 403 STEP_UP_REQUIRED when it is needed and absent. */
  confirm_password?: string;
}

export interface TestEmailResponse {
  ok: boolean;
  error_class: string | null;
  error_message: string | null;
  smtp_code: number | null;
  /** Human-readable next step for common SMTP failures; null when unmapped. */
  hint: string | null;
}

/* Admin home-page settings (post-Phase 10) */

export interface HomePageSettingsResponse {
  enabled: boolean;
}

export interface UpdateHomePageSettingsRequest {
  enabled: boolean;
}

/* What a person has sent that is still out (admin user page). */

export interface LiveShareItem {
  id: string;
  subject: string;
  kind: ShareKind;
  created_at: string;
  expires_at: string | null;
  file_count: number;
  has_public_link: boolean;
}

export interface LiveSharesResponse {
  /** At most 100; `total` and `with_public_link` count all of them. */
  items: LiveShareItem[];
  total: number;
  with_public_link: number;
}

export interface EndSharesResponse {
  ended: number;
  failed: number;
}

/* Admin 2FA enforcement policy (post-Phase 10) */

export interface RequiredGroupRef {
  id: number;
  name: string;
}

export interface TwofaPolicyResponse {
  required_roles: string[];
  required_group_ids: number[];
  required_groups: RequiredGroupRef[];
  /** False = inheriting from REQUIRE_2FA env (no kv override saved). */
  is_kv_overridden: boolean;
  /** Passkey sign-in (v2.27.0): a passkey alone signs in, and counts as 2FA. */
  passkey_signin: boolean;
}

export interface UpdateTwofaPolicyRequest {
  required_roles: string[];
  required_group_ids: number[];
  /** Omitted = leave the switch as it is. */
  passkey_signin?: boolean;
}

/* Admin site URL (kv override of APP_URL env, post-Phase 10) */

export interface SiteSettingsResponse {
  /** Currently effective URL (kv override → env fallback). */
  site_url: string;
  /** True when the value comes from the kv override. */
  has_db_override: boolean;
  /** The env value, so the UI can show "fallback to:". */
  env_app_url: string;
  /** Effective IANA timezone for human-facing timestamps. Defaults
   *  to "UTC" when the kv key is unset. */
  site_timezone: string;
}

export interface UpdateSiteSettingsRequest {
  /** Omitted = leave unchanged; null = clear (revert to env fallback);
   *  any other value = replace. */
  site_url?: string | null;
  /** Omitted = leave unchanged; empty string = clear back to default
   *  ("UTC"); any other value must be a valid IANA name. */
  site_timezone?: string | null;
}

/* Admin quarantine actions + settings (post-Phase 10) */

export interface QuarantineActionRequest {
  reason: string;
}

export interface QuarantineSettingsResponse {
  notify_admins: boolean;
}

export interface UpdateQuarantineSettingsRequest {
  notify_admins: boolean;
}

/* v1.1.6: AV engine status + manual signature reload. */

export interface AvStatusResponse {
  available: boolean;
  av_skip: boolean;
  /** "ClamAV 1.5.2" or similar; null when unavailable. */
  version: string | null;
  /** Signature revision number (e.g. "27543"); null when unavailable. */
  sigs_version: string | null;
  /** ctime-style date string from clamd (e.g. "Fri Apr 26 10:23:45 2026").
   *  Free-text - NOT an ISO datetime, so don't run it through
   *  formatInSiteTime. */
  sigs_date: string | null;
  /** Full VERSION reply for debugging when the parser splits weirdly. */
  raw: string | null;
  /** Populated when available=false and av_skip=false (real error). */
  error: string | null;
  /** ISO datetime of the most recent admin-triggered av_reload, or
   *  null if it's never been triggered. */
  last_reload_at: string | null;
}

export interface AvReloadResponse {
  ok: boolean;
  av_skip: boolean;
  raw: string;
}

// Admin-editable email templates (v1.25.0)
export interface EmailPlaceholderMeta {
  token: string;
  label: string;
  description: string;
  kind: string;
  required: boolean;
}

export interface EmailTemplateLocale {
  code: string;
  label: string;
}

export interface EmailTemplateSummaryItem {
  slug: string;
  group: string;
  has_override: Record<string, boolean>;
}

export interface EmailTemplatesListResponse {
  locales: EmailTemplateLocale[];
  groups: string[];
  items: EmailTemplateSummaryItem[];
  placeholders: Record<string, EmailPlaceholderMeta[]>;
}

export interface EmailTemplateItem {
  slug: string;
  group: string;
  locale: string;
  has_override: boolean;
  subject: string;
  body_html: string;
  default_subject: string;
  default_body: string;
  placeholders: EmailPlaceholderMeta[];
}

export interface UpdateEmailTemplateRequest {
  subject: string | null;
  body_html: string;
}

export interface PreviewEmailTemplateRequest {
  subject: string | null;
  body_html: string;
}

export interface PreviewEmailTemplateResponse {
  subject: string;
  text: string;
  html: string;
}

export interface TestSendEmailTemplateRequest {
  subject: string | null;
  body_html: string;
}

export interface TestSendEmailTemplateResponse {
  ok: boolean;
  error_class: string | null;
  error_message: string | null;
  smtp_code: number | null;
  hint: string | null;
  sent_to: string | null;
}

// Inbound mailbox / IMAP (v1.27.0)
export interface ImapSettingsResponse {
  enabled: boolean;
  use_smtp_credentials: boolean;
  host: string;
  port: number;
  user: string;
  is_password_set: boolean;
  tls_mode: 'implicit' | 'starttls' | 'none';
  mailbox: string;
  post_fetch_action: 'mark_read' | 'untouched' | 'move' | 'delete';
  move_folder: string;
  notify_mode: 'off' | 'human' | 'all';
  /** Refuse mail whose From matches no enabled user. Default true. */
  require_known_sender: boolean;
  /** Do not verify the mail server's certificate. Default false. */
  tls_insecure: boolean;
  last_poll_at: string | null;
  last_success_at: string | null;
}

export interface UpdateImapSettingsRequest {
  enabled: boolean;
  use_smtp_credentials: boolean;
  host: string;
  port: number;
  user: string;
  password: string | null;
  tls_mode: 'implicit' | 'starttls' | 'none';
  mailbox: string;
  post_fetch_action: 'mark_read' | 'untouched' | 'move' | 'delete';
  move_folder: string;
  notify_mode: 'off' | 'human' | 'all';
  require_known_sender: boolean;
  tls_insecure: boolean;
  /** The CALLER's own password (step-up), not the mailbox's: asked for only
   *  when the save would take the stored SMTP password ("use my outgoing email
   *  login") to another server or over a weaker connection - the server answers
   *  403 STEP_UP_REQUIRED until it is sent. */
  confirm_password?: string;
}

// Scheduled tasks / crons (v1.28.0)
export interface CronCounts {
  success: number;
  failure: number;
  running: number;
}

export interface CronScheduleItem {
  /** The task's code name: what logs and settings call it. */
  name: string;
  group: string;
  /** What the task is called and does, in the admin's language. */
  title: string;
  description: string;
  enabled: boolean;
  kind: 'interval' | 'daily';
  interval_minutes: number;
  daily_time: string;
  min_interval_minutes: number;
  last_run_at: string | null;
  last_status: 'running' | 'success' | 'failure' | null;
  last_duration_ms: number | null;
  last_error: string | null;
  next_run_at: string | null;
  last_24h: CronCounts;
  alert_on_failure: boolean;
  /** Set when the task runs more often than its own schedule (the release check on the testing channel). */
  runs_every_minutes?: number | null;
}

export interface CronListResponse {
  items: CronScheduleItem[];
  site_timezone: string;
  error_alerts_enabled: boolean;
}

export interface UpdateCronScheduleRequest {
  enabled: boolean;
  kind: 'interval' | 'daily';
  interval_minutes: number;
  daily_time: string;
  alert_on_failure: boolean;
}

export interface ErrorAlertSettingsResponse {
  enabled: boolean;
  source_http_5xx: boolean;
  source_http_4xx: boolean;
  /** Default for every task's `cron.<name>.alert_on_failure`; the per-task flag wins. */
  source_worker: boolean;
  recipients_mode: 'admins' | 'custom';
  custom_recipients: string[];
  cooldown_minutes: number;
  max_per_hour: number;
  /** Error LOG (decoupled from the alert switches above). */
  log_enabled: boolean;
  capture_4xx: boolean;
  http_4xx_codes: number[];
  retention_days: number;
}

export type UpdateErrorAlertSettingsRequest = ErrorAlertSettingsResponse;

export interface ImapTestResponse {
  ok: boolean;
  error: string | null;
  hint: string | null;
  folders: string[];
}

export interface ImapFetchNowResponse {
  ok: boolean;
  /** Why the poll did not run at all ("disabled", "already_running"). */
  skipped: string | null;
  /** Messages the poll passed over. */
  skipped_messages: number | null;
  error: string | null;
  fetched: number | null;
  ingested: number | null;
  mailbox: string | null;
  total: number | null;
  /** Mail left for the next runs (a run takes a bounded batch). */
  backlog: number | null;
  /** Messages the known-sender rule refused this run. */
  refused_unknown_sender: number | null;
}

export type InboxClass = 'normal' | 'bounce' | 'auto_reply';
export type InboxStatus = 'new' | 'read' | 'archived';

export interface InboxListItem {
  id: number;
  created_at: string;
  received_at: string | null;
  sender_email: string;
  sender_name: string | null;
  sender_user_id: number | null;
  subject: string;
  classification: InboxClass;
  status: InboxStatus;
  has_attachments: boolean;
}

export interface InboxListResponse {
  items: InboxListItem[];
  total: number;
  page: number;
  page_size: number;
  unread: number;
}

export interface InboxAttachmentItem {
  id: number;
  filename: string;
  content_type: string | null;
  size_bytes: number;
  av_state: 'pending' | 'clean' | 'infected';
}

export interface InboxDetail extends InboxListItem {
  to_addr: string | null;
  message_id: string | null;
  in_reply_to: string | null;
  body_text: string | null;
  body_html: string | null;
  attachments: InboxAttachmentItem[];
}

export interface UpdateInboxStatusRequest {
  status: InboxStatus;
}

/* Secrets (v2.24.0) - backend schemas/secret.py. Only RevealSecretResponse
 * carries a secret's content; everything else is metadata. */

export type SecretState = 'active' | 'burned' | 'expired' | 'revoked';
export type SecretViewScope = 'per_person' | 'per_recipient' | 'total';
export type SecretRecipientKind = 'user' | 'group' | 'email' | 'link';
export type SecretAccessOutcome = 'viewed' | 'wrong_passphrase' | 'locked' | 'burned';
export type SecretPolicyMode = 'everyone' | 'employees_admins' | 'admins_only';
export type PassphraseFailureMode = 'lock' | 'burn';

export interface SecretRecipientsRequest {
  user_ids: number[];
  group_ids: number[];
  emails: string[];
}

export interface CreateSecretRequest {
  content: string;
  label?: string | null;
  passphrase?: string | null;
  max_views?: number | null;
  view_scope?: SecretViewScope;
  /** UTC ISO datetime, or null = no expiry (then a view limit is required). */
  expires_at?: string | null;
  recipients?: SecretRecipientsRequest;
  create_link?: boolean;
  notify_on_view?: boolean;
  burn_on_failures?: boolean;
}

export interface SecretUserRef {
  id: number;
  display_name: string;
}

export interface SecretGroupRef {
  id: number;
  name: string;
}

export interface SecretMemberStatus {
  user: SecretUserRef;
  views_used: number;
  last_viewed_at: string | null;
  eligible: boolean;
  burned: boolean;
}

export interface SecretRecipientStatus {
  id: number;
  kind: SecretRecipientKind;
  user?: SecretUserRef | null;
  group?: SecretGroupRef | null;
  email?: string | null;
  views_used: number;
  views_left: number | null;
  failed_attempts: number;
  locked_until: string | null;
  burned: boolean;
  revoked: boolean;
  emailed_at: string | null;
  created_at: string;
  members?: SecretMemberStatus[];
}

export interface SecretEvent {
  at: string;
  outcome: SecretAccessOutcome;
  recipient_id: number | null;
  kind: SecretRecipientKind | null;
  user: SecretUserRef | null;
  email: string | null;
  ip: string | null;
}

export interface SecretRecipientSummary {
  users?: number;
  groups?: number;
  emails?: number;
  link?: boolean;
}

/** How an answer to a secret request came in. */
export type AnsweredVia = 'user' | 'email' | 'link';

export interface SecretResponse {
  id: string;
  state: SecretState;
  label: string | null;
  /** null for an answer to a request written without an account. */
  sender: SecretUserRef | null;
  created_at: string;
  ended_at: string | null;
  expires_at: string | null;
  max_views: number | null;
  view_scope: SecretViewScope;
  /** Sender and admins only; null for a recipient (who reads my_views_left). */
  views_used: number | null;
  has_passphrase: boolean;
  /** An answer to the reader's request, sealed to the passphrase they set. */
  has_request_passphrase?: boolean;
  notify_on_view: boolean;
  burn_after_failures: number | null;
  viewer_role: 'sender' | 'admin' | 'recipient';
  is_answer?: boolean;
  request_id?: string | null;
  answered_via?: AnsweredVia | null;
  answered_by_email?: string | null;
  /** Burn now is offered: the sender, the requester of an answer, an admin. */
  can_burn?: boolean;
  my_views_left?: number | null;
  can_reveal?: boolean;
  still_recipient?: boolean;
  burned_for_me?: boolean;
  my_failed_attempts?: number;
  recipients?: SecretRecipientStatus[];
  recipient_summary?: SecretRecipientSummary;
  events?: SecretEvent[];
  /** Create response only, when a link was made. */
  link_url?: string | null;
  link_qr_svg?: string | null;
}

export interface SecretListItem {
  id: string;
  state: SecretState;
  label: string | null;
  sender: SecretUserRef | null;
  created_at: string;
  ended_at: string | null;
  expires_at: string | null;
  max_views: number | null;
  view_scope: SecretViewScope;
  /** Sent box and the admin list; null in the received box. */
  views_used: number | null;
  has_passphrase: boolean;
  my_views_left?: number | null;
  recipient_summary?: SecretRecipientSummary | null;
  is_answer?: boolean;
  answered_via?: AnsweredVia | null;
  answered_by_email?: string | null;
}

export interface SecretListResponse {
  items: SecretListItem[];
  total?: number;
  page?: number;
  page_size?: number;
}

export interface RevealSecretRequest {
  passphrase?: string | null;
  request_passphrase?: string | null;
}

export interface RevealSecretResponse {
  content: string;
  views_left: number | null;
  ended: boolean;
}

export interface PublicSecretTokenRequest {
  token: string;
}

export interface PublicRevealSecretRequest extends PublicSecretTokenRequest {
  passphrase?: string | null;
}

export interface PublicSecretPeekResponse {
  requires_passphrase: boolean;
  label: string | null;
  sender_name: string | null;
  expires_at: string | null;
  views_left: number | null;
  locked_until: string | null;
  attempts_left: number | null;
}

export interface SecretLinkItem {
  recipient_id: number;
  kind: SecretRecipientKind;
  email: string | null;
  url: string | null;
  qr_svg: string | null;
}

export interface SecretLinksResponse {
  items: SecretLinkItem[];
}

export interface SecretLinkResponse {
  recipient_id: number;
  url: string;
  qr_svg: string;
}

export interface SecretAllowedUser {
  id: number;
  display_name: string;
  email: string;
  role: string;
}

export interface SecretAllowedGroup {
  id: number;
  name: string;
}

export interface SecretPolicySide {
  mode: SecretPolicyMode;
  allowed_user_ids: number[];
  allowed_group_ids: number[];
  allowed_users: SecretAllowedUser[];
  allowed_groups: SecretAllowedGroup[];
}

export interface SecretPolicyResponse {
  enabled: boolean;
  send: SecretPolicySide;
  external: SecretPolicySide;
  passphrase_failure_mode: PassphraseFailureMode;
}

export interface UpdateSecretPolicySide {
  mode: SecretPolicyMode;
  allowed_user_ids?: number[];
  allowed_group_ids?: number[];
}

export interface UpdateSecretPolicyRequest {
  enabled?: boolean | null;
  send?: UpdateSecretPolicySide | null;
  external?: UpdateSecretPolicySide | null;
  passphrase_failure_mode?: PassphraseFailureMode | null;
}

export interface AdminSecretListItem extends SecretListItem {
  sender_email: string | null;
}

export interface AdminSecretListResponse {
  items: AdminSecretListItem[];
  total?: number;
  page?: number;
  page_size?: number;
}

/* Secret requests (v2.24.0) - backend schemas/secret_request.py. Asking someone
 * for a secret; the answer becomes an ordinary secret for the requester, so no
 * type here ever carries a secret's text on the way out. */

export type SecretRequestState = 'open' | 'fulfilled' | 'cancelled' | 'expired';

export interface CreateSecretRequestRequest {
  label: string;
  note?: string | null;
  expires_at: string;
  answer_max_views?: number | null;
  answer_expires_in_sec?: number | null;
  passphrase?: string | null;
  recipients?: SecretRecipientsRequest;
  create_link?: boolean;
}

export interface SecretRequestTargetStatus {
  id: number;
  kind: SecretRecipientKind;
  user?: SecretUserRef | null;
  group?: SecretGroupRef | null;
  email?: string | null;
  notified_at?: string | null;
}

export interface SecretRequestResponse {
  id: string;
  state: SecretRequestState;
  /** Why it takes no answer, or null while open ("expired" also before the sweep). */
  closed_reason: string | null;
  label: string;
  note: string | null;
  requester: SecretUserRef;
  created_at: string;
  expires_at: string;
  ended_at: string | null;
  answer_max_views: number | null;
  answer_expires_in_sec: number | null;
  has_passphrase: boolean;
  viewer_role: 'requester' | 'target' | 'admin';
  can_answer?: boolean;
  targets?: SecretRequestTargetStatus[];
  target_summary?: SecretRecipientSummary;
  fulfilled_at?: string | null;
  answered_via?: AnsweredVia | null;
  answered_by?: SecretUserRef | null;
  answered_by_email?: string | null;
  answer_secret_id?: string | null;
  /** Create response only, when a link was made. */
  link_url?: string | null;
  link_qr_svg?: string | null;
}

export interface SecretRequestListItem {
  id: string;
  state: SecretRequestState;
  closed_reason: string | null;
  label: string;
  requester: SecretUserRef;
  created_at: string;
  expires_at: string;
  ended_at: string | null;
  has_passphrase: boolean;
  target_summary?: SecretRecipientSummary | null;
  answer_secret_id?: string | null;
  can_answer?: boolean;
}

export interface SecretRequestListResponse {
  items: SecretRequestListItem[];
  total?: number;
  page?: number;
  page_size?: number;
}

export interface AnswerSecretRequestRequest {
  content: string;
  passphrase?: string | null;
}

export interface AnswerSecretRequestResponse {
  ok: boolean;
  requester_name: string | null;
}

export interface PublicAnswerSecretRequestRequest extends PublicSecretTokenRequest {
  content: string;
  passphrase?: string | null;
}

export interface PublicSecretRequestPeekResponse {
  requester_name: string | null;
  label: string;
  note: string | null;
  expires_at: string;
  answer_max_views: number | null;
  answer_expires_in_sec: number | null;
  has_passphrase: boolean;
}

export interface SecretRequestLinkItem {
  target_id: number;
  kind: SecretRecipientKind;
  email: string | null;
  url: string | null;
  qr_svg: string | null;
}

export interface SecretRequestLinksResponse {
  items: SecretRequestLinkItem[];
}

export interface AdminSecretRequestListItem extends SecretRequestListItem {
  requester_email: string;
}

export interface AdminSecretRequestListResponse {
  items: AdminSecretRequestListItem[];
  total?: number;
  page?: number;
  page_size?: number;
}
