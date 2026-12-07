import api from './client';

import type { OIDCPreset } from './settings';

export interface ConnectStartResponse {
  redirect_url: string;
}

export interface OIDCLinkItem {
  provider_id: string;
  provider_name: string;
  preset: OIDCPreset;
  sub_hint: string;
}

export interface OIDCLinkResponse {
  link: OIDCLinkItem | null;
}

export function getOIDCLink() {
  return api.get<OIDCLinkResponse>('/account/oidc/links');
}

/** Step-up gated: 403 INVALID_PASSWORD on a wrong password. */
export function startConnect(providerId: string, password: string) {
  return api.post<ConnectStartResponse>(`/account/oidc/connect/start/${providerId}`, { password });
}

export function disconnectOIDC() {
  return api.delete('/account/oidc/links');
}
