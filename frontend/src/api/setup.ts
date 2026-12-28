import api from './client';
import type { Locale } from '@/types/api';

export interface SetupStatusResponse {
  required: boolean;
  token_required: boolean;
}

export interface CompleteSetupRequest {
  email: string;
  password: string;
  display_name: string;
  setup_token?: string | null;
  /** The language the wizard was shown in; the first admin's account locale. */
  locale?: Locale;
  /** The name every page and mail carries (the app name setting). */
  company_name?: string | null;
  /** IANA zone the times are shown in, e.g. Europe/Vienna. */
  timezone?: string | null;
  /** Storage limit a new client account starts with, GB; 0 = none. */
  client_quota_gb?: number | null;
  /** Optional features to start switched on. */
  features?: SetupFeature[];
}

/** The optional features the wizard offers; mirrors `SetupFeature` in
 * backend/app/schemas/setup.py. */
export type SetupFeature = 'secrets' | 'external_recipients' | 'share_approval' | 'passkey_signin';
export const SETUP_FEATURES: readonly SetupFeature[] = [
  'secrets',
  'external_recipients',
  'share_approval',
  'passkey_signin',
];

export interface CompleteSetupResponse {
  user_id: number;
  email: string;
}

export function getSetupStatus() {
  return api.get<SetupStatusResponse>('/setup/status');
}

export function completeSetup(payload: CompleteSetupRequest) {
  return api.post<CompleteSetupResponse>('/setup/admin', payload);
}
