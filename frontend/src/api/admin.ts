import api from './client';
import type {
  ActivateInviteRequest,
  ActivatedInviteResponse,
  AdminApiTokenItem,
  AdminApiTokenListResponse,
  AdminAuditResponse,
  AdminSettingsChangesResponse,
  AnalyticsResponse,
  EmailTemplatesListResponse,
  EmailTemplateItem,
  EndSharesResponse,
  LiveSharesResponse,
  UpdateEmailTemplateRequest,
  PreviewEmailTemplateRequest,
  PreviewEmailTemplateResponse,
  TestSendEmailTemplateRequest,
  TestSendEmailTemplateResponse,
  ImapSettingsResponse,
  UpdateImapSettingsRequest,
  ImapTestResponse,
  ImapFetchNowResponse,
  InboxListResponse,
  InboxDetail,
  UpdateInboxStatusRequest,
  CronListResponse,
  CronScheduleItem,
  UpdateCronScheduleRequest,
  WebhookItem,
  WebhookCreateResponse,
  WebhookDeliveryItem,
  AdminChangeEmailRequest,
  AdminChangeEmailResponse,
  AdminCreateApiTokenRequest,
  AdminErrorListResponse,
  AdminFileListResponse,
  AdminMailDetail,
  AdminMailListResponse,
  AdminMailResendResponse,
  AdminInviteListResponse,
  AdminInviteState,
  AdminSessionListResponse,
  AdminUserItem,
  AdminUserListResponse,
  CreateApiTokenResponse,
  CreateUserRequest,
  EmailChangePolicyResponse,
  EmailSettingsResponse,
  ErrorAlertSettingsResponse,
  AvReloadResponse,
  AvStatusResponse,
  ErasePreflight,
  EraseUserResponse,
  FilePreviewSettingsResponse,
  ForcePasswordResetResponse,
  HomePageSettingsResponse,
  PublicLinkPolicyResponse,
  QuarantineActionRequest,
  QuarantineSettingsResponse,
  RegenerateInviteResponse,
  ResendInviteResponse,
  ShareApprovalSettingsResponse,
  ShareDefaultsResponse,
  SiteSettingsResponse,
  TestEmailRequest,
  TestEmailResponse,
  TokenPolicyResponse,
  TwofaPolicyResponse,
  UpdateEmailChangePolicyRequest,
  UpdateEmailSettingsRequest,
  UpdateErrorAlertSettingsRequest,
  UpdateFilePreviewSettingsRequest,
  UpdateHomePageSettingsRequest,
  UpdatePublicLinkPolicyRequest,
  UpdateQuarantineSettingsRequest,
  UpdateShareApprovalSettingsRequest,
  UpdateShareDefaultsRequest,
  UpdateSiteSettingsRequest,
  UpdateTokenPolicyRequest,
  UpdateTwofaPolicyRequest,
  UpdateUserRequest,
  UserRole,
} from '@/types/api';

/** Every admin download that hands back a file. The instance's 30 s timeout is
 *  an XHR timeout, which covers the whole response BODY, so a quarantined
 *  archive, a mailed-in attachment, a backup or a long CSV export that took
 *  longer to arrive was aborted mid-transfer, every time, on every retry
 *  (audit 2026-12, F1-08). `directUpload` lifts it the same way. */
const FILE_DOWNLOAD = { responseType: 'blob', timeout: 0 } as const;

export function listUsers(
  params: {
    q?: string;
    role?: UserRole;
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<AdminUserListResponse>('/admin/users', { params });
}

// --- MOTD ----------------------------------------------------------------

export interface MotdSettingsResponse {
  enabled: boolean;
  text: string;
}

export interface UpdateMotdSettingsRequest {
  enabled: boolean;
  text: string;
}

export function getMotdSettings() {
  return api.get<MotdSettingsResponse>('/admin/settings/motd');
}

export function updateMotdSettings(payload: UpdateMotdSettingsRequest) {
  return api.put<MotdSettingsResponse>('/admin/settings/motd', payload);
}

// --- Updates (release-check) settings ------------------------------------
// Cadence/enable for the release-check cron lives on the Scheduled tasks page.

export interface UpdatesSettingsResponse {
  api_url: string;
}

export interface UpdateUpdatesSettingsRequest {
  api_url: string;
}

export function getUpdatesSettings() {
  return api.get<UpdatesSettingsResponse>('/admin/settings/updates');
}

export function updateUpdatesSettings(payload: UpdateUpdatesSettingsRequest) {
  return api.put<UpdatesSettingsResponse>('/admin/settings/updates', payload);
}

// --- Automatic updates ---------------------------------------------------
// Turning them on (or changing them while on) needs the admin's password: an
// automatic update skips the one every manual update asks for.

export type AutoUpdateScope = 'patch' | 'minor' | 'any';
/** Which releases this instance is offered: stable only, or pre-releases too. */
export type UpdateChannel = 'stable' | 'testing';

export interface AutoUpdateSettingsResponse {
  enabled: boolean;
  scope: AutoUpdateScope;
  channel: UpdateChannel;
  min_age_hours: number;
  skipped_tag: string | null;
}

export interface UpdateAutoUpdateSettingsRequest {
  enabled?: boolean;
  scope?: AutoUpdateScope;
  channel?: UpdateChannel;
  min_age_hours?: number;
  password?: string;
}

export function getAutoUpdateSettings() {
  return api.get<AutoUpdateSettingsResponse>('/admin/settings/auto-update');
}

export function updateAutoUpdateSettings(payload: UpdateAutoUpdateSettingsRequest) {
  return api.put<AutoUpdateSettingsResponse>('/admin/settings/auto-update', payload);
}

// --- Encryption at rest --------------------------------------------------
// Both directions need the admin's password; turning it on also needs the
// key-custody acknowledgement (backups restore encrypted files only with the
// instance's .env).

export interface EncryptionFileCounts {
  encrypted: number;
  plaintext: number;
  plaintext_bytes: number;
  awaiting_encryption: number;
}

export interface EncryptionAttachmentCounts {
  encrypted: number;
  plaintext: number;
}

export interface EncryptionLastRun {
  finished_at: string;
  encrypted: number;
  failed: number;
  deferred: number;
  skipped: number;
  remaining: number;
  stopped: 'budget' | 'insufficient_space' | 'disabled' | 'redis_unavailable' | null;
}

export interface EncryptionSettingsResponse {
  enabled: boolean;
  backend: string;
  files: EncryptionFileCounts;
  inbound_attachments: EncryptionAttachmentCounts;
  pending_purges: number;
  failed_purges: number;
  last_run: EncryptionLastRun | null;
  deferred: number | null;
  backfill_task_enabled: boolean;
}

export interface UpdateEncryptionSettingsRequest {
  enabled: boolean;
  acknowledge_key_custody?: boolean;
  password?: string;
}

export function getEncryptionSettings() {
  return api.get<EncryptionSettingsResponse>('/admin/settings/encryption');
}

export function updateEncryptionSettings(payload: UpdateEncryptionSettingsRequest) {
  return api.put<EncryptionSettingsResponse>('/admin/settings/encryption', payload);
}

export function retryFailedEncryption() {
  return api.post<EncryptionSettingsResponse>('/admin/settings/encryption/retry-failed');
}

// --- Advanced (registry-driven) settings ---

export type AdvancedSettingKind = 'int' | 'bool' | 'str';

export interface AdvancedSettingItem {
  key: string;
  group: string;
  kind: AdvancedSettingKind;
  value: number | boolean | string;
  default: number | boolean | string;
  is_overridden: boolean;
  min: number | null;
  max: number | null;
}

export interface AdvancedSettingsResponse {
  items: AdvancedSettingItem[];
}

export interface UpdateAdvancedSettingsRequest {
  // {key: value} to set, or {key: null} to reset that key to its default.
  updates: Record<string, number | boolean | string | null>;
}

export function getAdvancedSettings() {
  return api.get<AdvancedSettingsResponse>('/admin/settings/advanced');
}

export function updateAdvancedSettings(payload: UpdateAdvancedSettingsRequest) {
  return api.put<AdvancedSettingsResponse>('/admin/settings/advanced', payload);
}

export interface CheckUpdatesResult {
  ok: boolean;
  latest_version?: string;
  admins_notified?: number;
  url?: string;
  error?: string;
}

export function checkUpdatesNow() {
  return api.post<CheckUpdatesResult>('/admin/system/check-updates');
}

// --- System / ops view (operational audit) -------------------------------

export interface CronRunDTO {
  id: number;
  job_name: string;
  started_at: string | null;
  completed_at: string | null;
  status: 'running' | 'success' | 'failure';
  duration_ms: number | null;
  result_summary: Record<string, unknown> | null;
  error_msg: string | null;
}

export interface LiveChecks {
  /** Server time the probes ran (naive UTC ISO) - for "checked <time>". */
  checked_at: string | null;
  /** `error_type` is the failed probe's exception class; the message is in the server log. */
  db: { status: string; error_type: string | null };
  redis: { status: string; error_type: string | null };
  av: { status: string; error_type: string | null };
  /** The background worker's heartbeat: `ok`, `down` (stale or none on record) or `unknown` (Redis did not
   * answer). `last_seen` is its last tick, naive UTC ISO. */
  worker: { status: string; error_type: string | null; last_seen: string | null };
}

export interface SystemStatusResponse {
  live: LiveChecks;
  crons: {
    job_name: string;
    last_run: CronRunDTO | null;
    last_24h: { success: number; failure: number; running: number };
  }[];
  recent_failures: CronRunDTO[];
  email_undeliverable_24h: number;
  /** Self-update surface. `running` + `sha` are baked into the image;
   * `latest` + everything below come from `release_check` (daily; at least hourly on the testing channel)
   * cron polling the GitHub releases API. All `latest*` fields are null
   * until the first successful poll. */
  version: {
    running: string;
    sha: string;
    /** GitHub release page for the running tag (null for dev builds /
     * non-github mirrors). The latest version's changelog uses release_url. */
    running_release_url: string | null;
    latest: string | null;
    update_available: boolean;
    /** Every attempt (success OR failure) - display as "checked X ago". */
    last_check_at: string | null;
    /** Only successful attempts - used to gate retries server-side. */
    last_success_at: string | null;
    last_check_error: string | null;
    release_notes: string | null;
    release_url: string | null;
    release_published_at: string | null;
    /** The offered release is a GitHub pre-release (Testing channel). */
    latest_prerelease: boolean;
  };
  /** Absent from a server older than this page - a tab open across an update. */
  backup?: BackupStatus | null;
  /** False in production with no mail server: nothing the app mails leaves. */
  sends_mail?: boolean | null;
}

/** What the status page says about backups. `last` is null until
 * `scripts/backup.sh` has recorded a run on the host; `stale` is true then, and
 * when the last one is older than two days. `offsite` null = no offsite copy
 * is configured. */
export interface BackupStatus {
  last: { finished_at: string; name: string; offsite: boolean | null } | null;
  stale: boolean;
  env_copy_confirmed_at: string | null;
}

/** An admin states that a copy of `.env` is kept apart from the backups, or
 * takes that back. */
export function confirmEnvCopy(confirmed: boolean) {
  return api.put<BackupStatus>('/admin/system/env-copy-confirmed', { confirmed });
}

export function getSystemStatus() {
  return api.get<SystemStatusResponse>('/admin/system/status');
}

/** Enqueue a scheduled cron to run now on the worker. The status table
 * updates via the existing SSE 'cron_run' event when it finishes. */
export function runCron(jobName: string) {
  return api.post<{ job_name: string; queued: boolean }>(`/admin/system/crons/${encodeURIComponent(jobName)}/run`);
}

/** On-demand re-run of the liveness probes (db / redis / av). */
export function runLiveChecks() {
  return api.get<{ live: LiveChecks }>('/admin/system/live');
}

// Phase 4 - self-update.

export interface UpdaterStatus {
  current_tag: string;
  rollback_target: string | null;
  /** False when the pre-update alembic head was not captured: a rollback
   *  across a migration will then need a manual `alembic stamp`. */
  rollback_alembic_head_known?: boolean;
  job_in_progress: string | null;
  /** Admin setting: whether the Update dialog's backup box starts checked. */
  backup_default?: boolean;
  /** Admin setting: the updater backs up anyway when the release changes the database. */
  backup_on_db_change?: boolean;
  /** Automatic updates plus the `auto_update` task's schedule (Scheduled tasks). */
  auto_update?: AutoUpdateStatus | null;
}

export interface AutoUpdateStatus {
  enabled: boolean;
  scope: AutoUpdateScope;
  channel: UpdateChannel;
  min_age_hours: number;
  schedule_enabled: boolean;
  schedule_kind: 'interval' | 'daily';
  daily_time: string;
  interval_minutes: number;
  /** A release whose automatic install failed; not retried automatically. */
  skipped_tag: string | null;
}

export interface UpdaterJob {
  id: string;
  action: 'update' | 'rollback';
  target_tag: string;
  state: 'queued' | 'pulling' | 'restarting' | 'rolling_back' | 'healthy' | 'rolled_back' | 'failed';
  started_at: string;
  finished_at: string | null;
  log_tail: string[];
  error: string | null;
  previous_tag: string | null;
  rollback_reason: string | null;
  /** Progress detail beside `state` (planning, backing_up, syncing_infra, ...);
   *  absent from executors older than the pre-update backup. */
  phase?: string | null;
  /** Workspace-relative directory of the pre-update backup, when one was taken. */
  backup_dir?: string | null;
  /** Problems that did not fail the update (e.g. infra sync skipped). */
  warnings?: string[];
}

export function getUpdaterStatus() {
  return api.get<UpdaterStatus>('/admin/system/update-status');
}

export function getUpdaterJob(jobId: string) {
  return api.get<UpdaterJob>(`/admin/system/update-jobs/${jobId}`);
}

export interface UpdateApplyResult {
  job_id?: string;
  action?: string;
  target_tag?: string;
  // Set when the admin chose to postpone until transfers drain.
  postponed?: boolean;
  deadline_iso?: string;
}

export function applyUpdate(password: string, target_tag: string, postpone = false, backup?: boolean) {
  return api.post<UpdateApplyResult>('/admin/system/update', {
    password,
    target_tag,
    postpone,
    backup,
  });
}

export function applyRollback(password: string) {
  return api.post<{ job_id: string; action: string; target_tag: string }>('/admin/system/rollback', { password });
}

// Maintenance / drain-before-update (v1.34.0).
export interface PendingUpdate {
  target_tag: string;
  deadline_iso: string;
  /** Null when the automatic updater scheduled it. */
  requested_by_id: number | null;
  /** The backup choice made when postponing; null on an older record. */
  backup?: boolean | null;
  /** Who scheduled it: an admin's Postpone, or the automatic updater. */
  origin?: 'admin' | 'auto';
}

export interface TransferActivity {
  active_uploads: number;
  active_downloads: number;
  maintenance_enabled: boolean;
  pending_update: PendingUpdate | null;
}

export function getTransferActivity() {
  return api.get<TransferActivity>('/admin/system/transfer-activity');
}

export function forcePendingUpdate(password: string, backup?: boolean) {
  return api.post<UpdateApplyResult>('/admin/system/update/now', { password, backup });
}

export function cancelPendingUpdate() {
  return api.post<{ cancelled: boolean }>('/admin/system/update/cancel', {});
}

export interface MaintenanceSettingsResponse {
  enabled: boolean;
  message: string;
  active_uploads: number;
  active_downloads: number;
}

export function getMaintenanceSettings() {
  return api.get<MaintenanceSettingsResponse>('/admin/settings/maintenance');
}

export function updateMaintenanceSettings(payload: { enabled: boolean; message?: string }) {
  return api.put<MaintenanceSettingsResponse>('/admin/settings/maintenance', payload);
}

export function listInvites(
  params: {
    state?: AdminInviteState | 'all';
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<AdminInviteListResponse>('/admin/invites', { params });
}

export function revokeInvite(id: number) {
  return api.delete(`/admin/invites/${id}`);
}

export function regenerateInvite(id: number) {
  return api.post<RegenerateInviteResponse>(`/admin/invites/${id}/regenerate`);
}

export function resendInvite(id: number) {
  return api.post<ResendInviteResponse>(`/admin/invites/${id}/resend`);
}

export function activateInvite(id: number, payload: ActivateInviteRequest) {
  return api.post<ActivatedInviteResponse>(`/admin/invites/${id}/activate`, payload);
}

export function getUser(id: number) {
  return api.get<AdminUserItem>(`/admin/users/${id}`);
}

/** Create a user immediately - no invite, email pre-verified, set password. */
export function createUserDirect(payload: CreateUserRequest) {
  return api.post<AdminUserItem>('/admin/users', payload);
}

export function updateUser(id: number, payload: UpdateUserRequest) {
  return api.patch<AdminUserItem>(`/admin/users/${id}`, payload);
}

export function forcePasswordReset(id: number) {
  return api.post<ForcePasswordResetResponse>(`/admin/users/${id}/force-password-reset`);
}

/** What this person has sent that is still out, and what hangs on a public link. */
export function listLiveShares(id: number) {
  return api.get<LiveSharesResponse>(`/admin/users/${String(id)}/live-shares`);
}

/** End every share this person still has out (files deleted, links stop). */
export function endLiveShares(id: number) {
  return api.post<EndSharesResponse>(`/admin/users/${String(id)}/end-shares`);
}

/** Lift a login lockout now instead of after its window; returns the user. */
export function unlockUser(id: number) {
  return api.post<AdminUserItem>(`/admin/users/${id}/unlock`);
}

export function changeUserEmail(id: number, payload: AdminChangeEmailRequest) {
  return api.post<AdminChangeEmailResponse>(`/admin/users/${id}/email`, payload);
}

/** `password` is the acting admin's own, re-confirmed. Erasure is
 *  irreversible and had no re-auth gate at all, while the recoverable
 *  self-update routes have always required one. */
export function eraseUser(id: number, password: string) {
  return api.post<EraseUserResponse>(`/admin/users/${id}/erase`, { password });
}

/** What the irreversible erase is about to destroy. The endpoint has existed
 *  since the feature shipped and the SPA never called it, so the confirmation
 *  dialog asked for a decision without showing what it costs (audit
 *  2026-07-30, flow-erasure-10). */
export function erasePreflight(id: number) {
  return api.get<ErasePreflight>(`/admin/users/${id}/erase/preflight`);
}

/** The verifiable receipt PDF for a completed erasure, addressed by the audit
 *  row the erase response now returns. */
export function erasureReceiptPdf(auditId: number) {
  return api.get(`/admin/erasure-receipts/${auditId}/pdf`, FILE_DOWNLOAD);
}

/** The highest `page` the audit, mail and error log routes accept
 * (`Query(..., le=1000)` in routers/admin/{audit,mail,errors}.py; pinned by
 * backend/tests/test_frontend_log_page_cap.py). The pager used to offer page
 * 1001 and get a 422 back. */
export const ADMIN_LOG_MAX_PAGE = 1000;

export function listAuditLog(
  params: {
    event_type?: string;
    actor_user_id?: number;
    target_type?: string;
    target_id?: string;
    from?: string;
    to?: string;
    page?: number;
    page_size?: number;
    cursor?: string;
  } = {},
) {
  return api.get<AdminAuditResponse>('/admin/audit-log', { params });
}

/** The newest settings changes, newest first (the Overview panel). */
export function listSettingsChanges(limit = 8) {
  return api.get<AdminSettingsChangesResponse>('/admin/audit-log/settings-changes', {
    params: { limit },
  });
}

// Outbound webhooks (v1.19.0).
export function listWebhooks() {
  return api.get<WebhookItem[]>('/admin/webhooks');
}
export function getWebhookEvents() {
  return api.get<{ events: string[] }>('/admin/webhooks/events');
}
export function createWebhook(payload: { name: string; url: string; event_types: string[] }) {
  return api.post<WebhookCreateResponse>('/admin/webhooks', payload);
}
export function updateWebhook(id: number, payload: { active: boolean }) {
  return api.patch<WebhookItem>(`/admin/webhooks/${id}`, payload);
}
export function deleteWebhook(id: number) {
  return api.delete(`/admin/webhooks/${id}`);
}
export function testWebhook(id: number) {
  return api.post(`/admin/webhooks/${id}/test`);
}
export function listWebhookDeliveries(id: number) {
  return api.get<WebhookDeliveryItem[]>(`/admin/webhooks/${id}/deliveries`);
}
export function retryWebhookDelivery(deliveryId: number) {
  return api.post(`/admin/webhook-deliveries/${deliveryId}/retry`);
}

// Analytics dashboard (v1.18.0). CSV goes through axios (responseType blob) so
// the bearer is attached - a plain <a href> can't authenticate an admin GET.
export function getAnalytics(days: number) {
  return api.get<AnalyticsResponse>('/admin/analytics', { params: { days } });
}

export function exportAnalyticsCsv(days: number) {
  return api.get('/admin/analytics/export.csv', { ...FILE_DOWNLOAD, params: { days } });
}

// CSV export goes through axios (responseType blob) so the in-memory bearer is
// attached - a plain <a href> can't authenticate a bearer-gated admin GET.
export function exportAuditCsv(params: Record<string, string> = {}) {
  return api.get('/admin/audit-log/export.csv', { ...FILE_DOWNLOAD, params });
}

// Mail log (v1.11.0)

export function listMailLog(
  params: {
    q?: string;
    recipient_email?: string;
    recipient_user_id?: number;
    category?: string;
    status?: string;
    from?: string;
    to?: string;
    page?: number;
    page_size?: number;
    cursor?: string;
  } = {},
) {
  return api.get<AdminMailListResponse>('/admin/mail-log', { params });
}

export function getMailLogDetail(id: number) {
  return api.get<AdminMailDetail>(`/admin/mail-log/${id}`);
}

export function resendMailLog(id: number) {
  return api.post<AdminMailResendResponse>(`/admin/mail-log/${id}/resend`);
}

export function exportMailCsv(params: Record<string, string> = {}) {
  return api.get('/admin/mail-log/export.csv', { ...FILE_DOWNLOAD, params });
}

export function listErrorLog(
  params: {
    code?: string;
    status_code?: number;
    source?: string;
    ip?: string;
    from?: string;
    to?: string;
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<AdminErrorListResponse>('/admin/error-log', { params });
}

export function exportErrorCsv(params: Record<string, string> = {}) {
  return api.get('/admin/error-log/export.csv', { ...FILE_DOWNLOAD, params });
}

// API token policy + admin inventory (post-Phase 10)

export function getTokenPolicy() {
  return api.get<TokenPolicyResponse>('/admin/settings/api-tokens/policy');
}

export function updateTokenPolicy(payload: UpdateTokenPolicyRequest) {
  return api.put<TokenPolicyResponse>('/admin/settings/api-tokens/policy', payload);
}

export function adminListApiTokens(
  params: {
    q?: string;
    owner_id?: number;
    status?: 'active' | 'disabled' | 'revoked' | 'expired';
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<AdminApiTokenListResponse>('/admin/api-tokens', { params });
}

export function adminCreateApiToken(payload: AdminCreateApiTokenRequest) {
  return api.post<CreateApiTokenResponse>('/admin/api-tokens', payload);
}

export function adminDisableApiToken(id: number) {
  return api.post<AdminApiTokenItem>(`/admin/api-tokens/${id}/disable`);
}

export function adminReactivateApiToken(id: number) {
  return api.post<AdminApiTokenItem>(`/admin/api-tokens/${id}/reactivate`);
}

export function adminRevokeApiToken(id: number) {
  return api.delete(`/admin/api-tokens/${id}`);
}

// Admin file history (post-Phase 10)

export function adminListFiles(
  params: {
    q?: string;
    state?: string;
    uploader_id?: number;
    share_state?: string;
    orphaned?: boolean;
    include_inactive?: boolean;
    from?: string;
    to?: string;
    sort?: string;
    direction?: 'asc' | 'desc';
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<AdminFileListResponse>('/admin/files', { params });
}

/** Free an orphaned file's bytes + the uploader's quota immediately. */
export function adminReclaimFile(fileId: string) {
  return api.post<void>(`/admin/files/${fileId}/reclaim`);
}

/** Admin hard-delete any file's bytes (frees quota, audits as admin). */
export function adminDeleteFile(fileId: string) {
  return api.delete<void>(`/admin/files/${fileId}`);
}

// Admin session oversight (v1.7.0)

export function adminListSessions(
  params: {
    q?: string;
    user_id?: number;
    include_inactive?: boolean;
    sort?: 'created_at' | 'last_used_at' | 'expires_at';
    direction?: 'asc' | 'desc';
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<AdminSessionListResponse>('/admin/sessions', { params });
}

export function adminRevokeSession(sessionId: number) {
  return api.delete<{ revoked: number }>(`/admin/sessions/${sessionId}`);
}

export function adminRevokeUserSessions(userId: number) {
  return api.delete<{ revoked: number }>(`/admin/users/${userId}/sessions`);
}

// Public link policy (post-Phase 10)

export function getPublicLinkPolicy() {
  return api.get<PublicLinkPolicyResponse>('/admin/settings/public-links/policy');
}

export function updatePublicLinkPolicy(payload: UpdatePublicLinkPolicyRequest) {
  return api.put<PublicLinkPolicyResponse>('/admin/settings/public-links/policy', payload);
}

// Email / SMTP settings (post-Phase 10)

export function getEmailSettings() {
  return api.get<EmailSettingsResponse>('/admin/settings/email');
}

export function updateEmailSettings(payload: UpdateEmailSettingsRequest) {
  return api.put<EmailSettingsResponse>('/admin/settings/email', payload);
}

export function testEmailSend(payload: TestEmailRequest) {
  return api.post<TestEmailResponse>('/admin/settings/email/test', payload);
}

// Home page enable/disable (post-Phase 10)

export function getHomePageSettings() {
  return api.get<HomePageSettingsResponse>('/admin/settings/home-page');
}

export function updateHomePageSettings(payload: UpdateHomePageSettingsRequest) {
  return api.put<HomePageSettingsResponse>('/admin/settings/home-page', payload);
}

// In-browser file preview enable/disable (v1.23.0)

export function getFilePreviewSettings() {
  return api.get<FilePreviewSettingsResponse>('/admin/settings/file-preview');
}

export function updateFilePreviewSettings(payload: UpdateFilePreviewSettingsRequest) {
  return api.put<FilePreviewSettingsResponse>('/admin/settings/file-preview', payload);
}

// Share-approval policy (v1.24.0)

export function getShareApprovalSettings() {
  return api.get<ShareApprovalSettingsResponse>('/admin/settings/share-approval');
}

export function updateShareApprovalSettings(payload: UpdateShareApprovalSettingsRequest) {
  return api.put<ShareApprovalSettingsResponse>('/admin/settings/share-approval', payload);
}

// Site URL (kv override of APP_URL env)

export function getSiteSettings() {
  return api.get<SiteSettingsResponse>('/admin/settings/site');
}

export function updateSiteSettings(payload: UpdateSiteSettingsRequest) {
  return api.put<SiteSettingsResponse>('/admin/settings/site', payload);
}

// Branding (logo + surfaces + link) + legal pages (v1.31.0)

export interface BrandingLogoMeta {
  present: boolean;
  filename: string | null;
  content_type: string | null;
  url: string | null;
}

export interface BrandingSettingsResponse {
  logo: BrandingLogoMeta;
  show_header: boolean;
  show_login: boolean;
  show_public: boolean;
  show_email: boolean;
  show_client: boolean;
  powered_by: boolean;
  link_url: string | null;
}

export interface UpdateBrandingSettingsRequest {
  show_header?: boolean;
  show_login?: boolean;
  show_public?: boolean;
  show_email?: boolean;
  show_client?: boolean;
  powered_by?: boolean;
  link_url?: string | null;
}

export function getBrandingSettings() {
  return api.get<BrandingSettingsResponse>('/admin/settings/branding');
}

export function updateBrandingSettings(payload: UpdateBrandingSettingsRequest) {
  return api.put<BrandingSettingsResponse>('/admin/settings/branding', payload);
}

export function uploadBrandingLogo(file: File) {
  const form = new FormData();
  form.append('file', file);
  return api.post<BrandingSettingsResponse>('/admin/settings/branding/logo', form);
}

export function deleteBrandingLogo() {
  return api.delete<BrandingSettingsResponse>('/admin/settings/branding/logo');
}

export interface LegalDoc {
  enabled: boolean;
  en: string;
  de: string;
}

export interface LegalSettingsResponse {
  imprint: LegalDoc;
  privacy: LegalDoc;
}

export function getLegalSettings() {
  return api.get<LegalSettingsResponse>('/admin/settings/legal');
}

export function updateLegalSettings(payload: LegalSettingsResponse) {
  return api.put<LegalSettingsResponse>('/admin/settings/legal', payload);
}

// 2FA enforcement policy (post-Phase 10)

export function getTwofaPolicy() {
  return api.get<TwofaPolicyResponse>('/admin/settings/twofa');
}

export function updateTwofaPolicy(payload: UpdateTwofaPolicyRequest) {
  return api.put<TwofaPolicyResponse>('/admin/settings/twofa', payload);
}

// Email-change policy (v1.13.0)

export function getEmailChangePolicy() {
  return api.get<EmailChangePolicyResponse>('/admin/settings/email-change');
}

export function updateEmailChangePolicy(payload: UpdateEmailChangePolicyRequest) {
  return api.put<EmailChangePolicyResponse>('/admin/settings/email-change', payload);
}

// Quarantine - admin actions on infected files + notification toggle

export function adminQuarantineRelease(fileId: string, payload: QuarantineActionRequest) {
  return api.post<void>(`/admin/files/${fileId}/quarantine/release`, payload);
}

/** The quarantined bytes, for analysis. A Blob: the caller saves it. */
export function adminQuarantineDownload(fileId: string) {
  return api.get<Blob>(`/admin/files/${fileId}/quarantine/download`, FILE_DOWNLOAD);
}

export function adminQuarantinePurge(fileId: string) {
  return api.delete<void>(`/admin/files/${fileId}/quarantine`);
}

export function getQuarantineSettings() {
  return api.get<QuarantineSettingsResponse>('/admin/settings/quarantine');
}

export function updateQuarantineSettings(payload: UpdateQuarantineSettingsRequest) {
  return api.put<QuarantineSettingsResponse>('/admin/settings/quarantine', payload);
}

export function getErrorAlertSettings() {
  return api.get<ErrorAlertSettingsResponse>('/admin/settings/error-alerts');
}

export function updateErrorAlertSettings(payload: UpdateErrorAlertSettingsRequest) {
  return api.put<ErrorAlertSettingsResponse>('/admin/settings/error-alerts', payload);
}

/* v1.1.6: AV engine read-only status + manual reload. */

export function getAvStatus() {
  return api.get<AvStatusResponse>('/admin/quarantine/av-status');
}

export function reloadAvSignatures() {
  return api.post<AvReloadResponse>('/admin/quarantine/av-reload');
}

export function getShareDefaults() {
  return api.get<ShareDefaultsResponse>('/admin/settings/share-defaults');
}

export function updateShareDefaults(payload: UpdateShareDefaultsRequest) {
  return api.put<ShareDefaultsResponse>('/admin/settings/share-defaults', payload);
}

// Admin-editable email templates (v1.25.0)
const _et = (slug: string, locale: string) =>
  `/admin/settings/email-templates/${encodeURIComponent(slug)}/${encodeURIComponent(locale)}`;

export function getEmailTemplates() {
  return api.get<EmailTemplatesListResponse>('/admin/settings/email-templates');
}

export function getEmailTemplate(slug: string, locale: string) {
  return api.get<EmailTemplateItem>(_et(slug, locale));
}

export function updateEmailTemplate(slug: string, locale: string, payload: UpdateEmailTemplateRequest) {
  return api.put<EmailTemplateItem>(_et(slug, locale), payload);
}

export function resetEmailTemplate(slug: string, locale: string) {
  return api.delete<EmailTemplateItem>(_et(slug, locale));
}

export function previewEmailTemplate(slug: string, locale: string, payload: PreviewEmailTemplateRequest) {
  return api.post<PreviewEmailTemplateResponse>(`${_et(slug, locale)}/preview`, payload);
}

export function testSendEmailTemplate(slug: string, locale: string, payload: TestSendEmailTemplateRequest) {
  return api.post<TestSendEmailTemplateResponse>(`${_et(slug, locale)}/test-send`, payload);
}

// Inbound mailbox / IMAP (v1.27.0)
export function getImapSettings() {
  return api.get<ImapSettingsResponse>('/admin/settings/imap');
}

export function updateImapSettings(payload: UpdateImapSettingsRequest) {
  return api.put<ImapSettingsResponse>('/admin/settings/imap', payload);
}

export function testImap(body?: {
  host: string;
  port: number;
  user: string;
  /** The IMAP ACCOUNT's password. Not the caller's - see confirm_password. */
  password: string | null;
  tls_mode: string;
  mailbox: string;
  /** The on-screen "accept any certificate" toggle. */
  tls_insecure?: boolean;
  /** The admin's OWN password, re-confirmed. Only needed when testing a server
   *  other than the saved one while relying on the stored credentials. */
  confirm_password?: string;
}) {
  return api.post<ImapTestResponse>('/admin/settings/imap/test', body ?? {});
}

export function fetchInboxNow() {
  return api.post<ImapFetchNowResponse>('/admin/settings/imap/fetch-now');
}

export function listInbox(
  params: {
    q?: string;
    classification?: string;
    status?: string;
    sender_email?: string;
    page?: number;
    page_size?: number;
  } = {},
) {
  return api.get<InboxListResponse>('/admin/inbox', { params });
}

export function getInboxUnreadCount() {
  return api.get<{ unread: number }>('/admin/inbox/unread-count');
}

export function getInboxMessage(id: number) {
  return api.get<InboxDetail>(`/admin/inbox/${id}`);
}

export function updateInboxStatus(id: number, payload: UpdateInboxStatusRequest) {
  return api.patch<InboxDetail>(`/admin/inbox/${id}`, payload);
}

export function deleteInboxMessage(id: number) {
  return api.delete(`/admin/inbox/${id}`);
}

export function downloadInboxAttachment(msgId: number, attId: number) {
  return api.get(`/admin/inbox/${msgId}/attachments/${attId}/download`, FILE_DOWNLOAD);
}

// --- Scheduled tasks / crons (v1.28.0) -----------------------------------
export function getCrons() {
  return api.get<CronListResponse>('/admin/crons');
}

export function updateCronSchedule(name: string, payload: UpdateCronScheduleRequest) {
  return api.put<CronScheduleItem>(`/admin/crons/${encodeURIComponent(name)}`, payload);
}

// --- Configuration backup / restore (v1.33.0) ---------------------------

export type BackupCategory = 'settings_branding' | 'oidc_webhooks' | 'groups' | 'users' | 'logs';
export type BackupSecretMode = 'passphrase' | 'ciphertext' | 'exclude';

export interface BackupExportRequest {
  categories: BackupCategory[];
  secret_mode: BackupSecretMode;
  passphrase?: string | null;
  include_env?: boolean;
  /** The acting admin's OWN password, re-confirmed. Distinct from
   *  `passphrase`, which encrypts the artifact: this one proves the session
   *  still belongs to the admin before secrets are read back out. */
  password: string;
}

export interface BackupImportSummary {
  dry_run: boolean;
  secret_mode: string;
  categories: string[];
  shares_to_invalidate: number;
  files_deleted: number;
  /** v2.24.0: active secrets the import burns. */
  secrets_to_burn?: number;
  secret_requests_to_cancel?: number;
  counts: Record<string, unknown>;
  purged_users: string[];
  purged_groups: string[];
  sessions_revoked: number;
  env_snapshot_present: boolean;
  env_dotenv: string | null;
  version_warning: string | null;
  warnings: string[];
  /** What the import INSTALLS, named rather than counted (audit #2). */
  admins_installed?: string[];
  oidc_issuers?: string[];
  webhook_urls?: string[];
  /** Where the import sends all mail, error alerts and update checks, and an
   *  encryption-at-rest switch it flips (audit B6-08). */
  smtp_relay?: string | null;
  smtp_user?: string | null;
  error_alert_recipients?: string[];
  updates_api_url?: string | null;
  encryption_at_rest_turned?: 'on' | 'off' | null;
}

// Export goes through axios (responseType blob) so the in-memory bearer is
// attached - a plain <a href> can't authenticate a bearer-gated admin POST.
export function exportConfigBackup(payload: BackupExportRequest) {
  return api.post('/admin/backup/export', payload, FILE_DOWNLOAD);
}

export function previewBackupImport(file: File, passphrase?: string) {
  const form = new FormData();
  form.append('file', file);
  if (passphrase) form.append('passphrase', passphrase);
  return api.post<BackupImportSummary>('/admin/backup/import/preview', form);
}

/** `password` is the acting admin's own, re-confirmed - separate from
 *  `passphrase`, which decrypts the artifact. Import replaces users, purges
 *  identities, invalidates every share and deletes the bytes. */
export function importConfigBackup(file: File, passphrase: string | undefined, password: string) {
  const form = new FormData();
  form.append('file', file);
  if (passphrase) form.append('passphrase', passphrase);
  form.append('confirm', 'true');
  form.append('password', password);
  return api.post<BackupImportSummary>('/admin/backup/import', form);
}

// --- Scan guard (auto-block scanning sources) -------------------------------

export function getScanGuardSettings() {
  return api.get<ScanGuardSettings>('/admin/scan-guard');
}

export function updateScanGuardSettings(payload: UpdateScanGuardSettings) {
  return api.put<ScanGuardSettings>('/admin/scan-guard', payload);
}

export type IpBlockStatus = 'active' | 'released' | 'expired' | 'all';

export interface IpBlockListParams {
  status?: IpBlockStatus;
  reason?: string;
  source?: 'auto' | 'manual';
  is_network?: boolean;
  /** Substring match on the subject. */
  q?: string;
  /** An address: matches its own row AND any range containing it. */
  covers?: string;
  page?: number;
  page_size?: number;
}

export function listIpBlocks(params: IpBlockListParams = {}) {
  return api.get<IpBlockListResponse>('/admin/scan-guard/blocks', { params });
}

export function createIpBlock(payload: { subject: string; minutes: number; note?: string | null }) {
  return api.post<IpBlockRow>('/admin/scan-guard/blocks', payload);
}

export function releaseIpBlock(id: number) {
  return api.delete(`/admin/scan-guard/blocks/${id}`);
}

export function releaseAllIpBlocks() {
  return api.post<{ released: number }>('/admin/scan-guard/blocks/release-all');
}

/** Release AND allowlist in one request - the two halves share a transaction,
 *  so a failure leaves the block in force rather than un-blocking a source the
 *  guard would immediately re-block. */
export function allowIpBlock(id: number) {
  return api.post<AllowBlockResponse>(`/admin/scan-guard/blocks/${id}/allow`);
}

export function getScanGuardAllowlist() {
  return api.get<AllowlistResponse>('/admin/scan-guard/allowlist');
}

export function addScanGuardAllowlistEntry(entry: string) {
  return api.post<AllowlistResponse>('/admin/scan-guard/allowlist', { entry });
}

export function removeScanGuardAllowlistEntry(entry: string) {
  // A query parameter, not a path segment: a CIDR carries a `/`, and proxies
  // routinely normalise a percent-encoded one back into a separator.
  return api.delete<AllowlistResponse>('/admin/scan-guard/allowlist', {
    params: { entry },
  });
}

export function getScanGuardWatchlist(limit = 50) {
  return api.get<WatchlistResponse>('/admin/scan-guard/watchlist', {
    params: { limit },
  });
}

export interface ScanGuardSettings {
  enabled: boolean;
  signal_probe_path: boolean;
  signal_api_404: boolean;
  signal_auth_failure: boolean;
  escalation: boolean;
  network_escalation: boolean;
  watchlist: boolean;
  notify_mode: 'off' | 'every_block';
  /** Read-only here. Written through the allowlist endpoints, which serialise
   *  on a row lock - carrying the whole CSV on this form made it a second
   *  writer that erased entries added elsewhere. */
  allowlist: string;
  extra_paths: string;
  ignore_paths: string;
  threshold: number;
  auth_threshold: number;
  window_sec: number;
  block_minutes: number;
  max_block_minutes: number;
  min_distinct_paths: number;
  network_threshold: number;
  network_lookback_hours: number;
  max_new_blocks_per_min: number;
  network_prefix_v6: number;
  active_ip_blocks: number;
  active_network_blocks: number;
}

/** The PUT body: the policy fields only. The live counts are read-only, and
 *  `allowlist` is state owned by its own endpoints. */
export type UpdateScanGuardSettings = Omit<
  ScanGuardSettings,
  'active_ip_blocks' | 'active_network_blocks' | 'allowlist'
>;

export interface IpBlockRow {
  id: number;
  subject: string;
  network: string;
  is_network: boolean;
  reason: string;
  source: string;
  hit_count: number;
  strikes: number;
  last_path: string | null;
  created_at: string;
  expires_at: string;
  released_at: string | null;
  released_by_id: number | null;
  note: string | null;
}

export interface IpBlockListResponse {
  items: IpBlockRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface AllowlistResponse {
  entries: string[];
  /** Stored but unparseable, so the guard ignores them. Surfaced rather than
   *  hidden: an entry that protects nothing must not look like one that does. */
  invalid: string[];
}

export interface AllowBlockResponse {
  block: IpBlockRow;
  allowlist: string[];
}

export interface WatchRow {
  ip: string;
  offences: number;
  last_signal: string | null;
  last_path: string | null;
  last_seen: string | null;
}

export interface WatchlistResponse {
  /** False when Redis could not answer. The page shows a notice and the
   *  DB-backed block table still works. */
  available: boolean;
  enabled: boolean;
  window_sec: number;
  threshold: number;
  auth_threshold: number;
  items: WatchRow[];
}
