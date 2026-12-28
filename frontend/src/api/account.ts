import type { AxiosRequestConfig } from 'axios';

import api from './client';
import type { AdminNavCollapseMode, Formality, Locale, MeResponse, SessionListResponse, UserRole } from '@/types/api';

export interface InviteRequest {
  email: string;
  display_name_hint: string;
  target_role: UserRole;
  initial_group_ids?: number[];
}

export interface InviteResponse {
  ok: boolean;
  email: string;
  expires_at: string;
}

export function getMe(config?: AxiosRequestConfig) {
  return api.get<MeResponse>('/account/me', config);
}

/** Set the account's language; with `formality`, also its form of address
 *  (null = back to the instance's default, left out = unchanged). */
export function updateLocale(locale: Locale, formality?: Formality | null) {
  return api.patch<MeResponse>('/account/locale', formality === undefined ? { locale } : { locale, formality });
}

export function updateDisplayName(display_name: string) {
  return api.patch<MeResponse>('/account/display-name', { display_name });
}

export function updateDefaultLandingPage(default_landing_page: string | null) {
  return api.patch<MeResponse>('/account/default-landing-page', {
    default_landing_page,
  });
}

/** Admin-only: set the sidebar collapse mode. `null` clears to the system
 *  default (accordion). The backend resets the open-set on a mode change. */
export function updateAdminNavMode(mode: AdminNavCollapseMode | null) {
  return api.patch<MeResponse>('/account/admin-nav-mode', { mode });
}

/** Admin-only: persist the set of open sidebar category keys (synced across
 *  devices). An empty array is a valid "all collapsed" value. */
export function updateAdminNavOpenCategories(open: string[]) {
  return api.patch<MeResponse>('/account/admin-nav-open', { open });
}

export function changePassword(payload: { current_password: string; new_password: string }) {
  // The response carries a FRESH session for this device: the route revokes
  // every refresh token, this one included (audit #2).
  return api.post<{ ok: boolean; access_token?: string; expires_in_seconds?: number }>(
    '/account/change-password',
    payload,
  );
}

/** Self-service email change (gated on the `email_change.self_service` policy). */
export function requestEmailChange(payload: { new_email: string; current_password: string }) {
  return api.post<{ ok: boolean; applied: boolean; mode: string }>('/account/email', payload);
}

export interface PendingEmailChange {
  new_email: string;
  expires_at: string;
}

export interface PendingEmailChangeResponse {
  pending: PendingEmailChange | null;
}

export interface CancelEmailChangeResponse {
  ok: boolean;
  cancelled: number;
}

/** My own pending email change (waiting for its confirmation link), if any. */
export function getPendingEmailChange() {
  return api.get<PendingEmailChangeResponse>('/account/email');
}

/** Withdraw my pending email change; its confirmation link stops working. */
export function cancelOwnEmailChange() {
  return api.delete<CancelEmailChangeResponse>('/account/email');
}

// Sessions live under /auth (not /account) so the refresh cookie - which is
// path-scoped to /api/auth - is sent, letting the backend flag the current
// session and keep it on "sign out others".
export function listSessions() {
  return api.get<SessionListResponse>('/auth/sessions');
}

export function revokeSession(id: number) {
  return api.delete(`/auth/sessions/${id}`);
}

/** Revoke every session except the current device. */
export function revokeOtherSessions() {
  return api.post<{ revoked: number }>('/auth/sessions/revoke-others');
}

export function inviteUser(payload: InviteRequest) {
  return api.post<InviteResponse>('/account/invite', payload);
}

/** What an invitation form says before anything is sent: how long a link stays
 * valid (the admin's setting) and whether this instance sends the mail at all
 * (false in production with no mail server set up). */
export interface InviteInfoResponse {
  valid_hours: number;
  sends_mail: boolean;
}

export function getInviteInfo() {
  return api.get<InviteInfoResponse>('/account/invite-info');
}
