/**
 * API client for runtime application settings.
 */

import { apiGet, apiPost, apiPut } from "../client";

export interface AppSettings {
  // Credentials (Sources & Targets)
  plex_host: string;
  plex_token_set: boolean;
  jellyfin_server_url: string;
  jellyfin_api_key_set: boolean;
  jellyfin_user_id: string;
  ytmusic_auth_set: boolean;

  // Infrastructure (logging/concurrency/DB pool knobs persist now and apply
  // after the affected API/worker process restarts; max_bulk_operations is live)
  yt_dlp_timeout: number;
  ytmusic_explore_timeout_seconds: number;
  celery_log_level: string;
  log_format: string;
  celery_worker_concurrency: number;
  db_pool_timeout_seconds: number;
  db_statement_timeout_ms: number;
  source_playlist_cache_ttl_seconds: number;
  explore_cache_ttl_seconds: number;
  session_ttl_hours: number;
  max_bulk_operations: number;

  // Retention (persisted immediately; Celery worker restart required)
  history_retention_enabled: boolean;
  sync_run_retention_days: number;
  audit_log_retention_days: number;
  retention_batch_size: number;

  // Network
  behind_proxy: boolean;
  trusted_proxies: string[];

  // Security & Server
  require_auth: boolean;
  app_url: string;
  plex_client_id: string;
  secret_key_set: boolean;

  // Optional OIDC (UI-owned; client secret is write-only, only *_set exposed)
  oidc_enabled: boolean;
  oidc_issuer_url: string;
  oidc_client_id: string;
  oidc_client_secret_set: boolean;
  oidc_redirect_uri: string;
  oidc_allowed_groups: string;

  // Saved keys that only take effect after the affected process restarts
  restart_required?: string[];
}

/**
 * Settings write payload. Omitted fields keep their stored value; for the
 * write-only `oidc_client_secret`, an empty/omitted value keeps the stored
 * secret, a non-empty string replaces it, and explicit `null` clears it.
 * Never send the mask placeholder or a previously rendered secret.
 */
export type SettingsUpdate = Partial<
  Omit<AppSettings, "oidc_client_secret_set" | "restart_required">
> & {
  oidc_client_secret?: string | null;
  [key: string]: unknown;
};

/** One configured field of a sync target, projected from factory metadata. */
export interface TargetConfigField {
  key: string;
  label: string;
  type: string;
  placeholder?: string;
  hint?: string;
  sensitive: boolean;
  required: boolean;
}

/** Generic sync-target metadata served by ``GET /v1/targets/``. */
export interface TargetInfo {
  id: string;
  name: string;
  display_name?: string;
  required_keys: string[];
  sensitive_keys: string[];
  config_fields: TargetConfigField[];
}

export interface SetupRequest {
  secret_key: string;
  require_auth: boolean;
  setup_token?: string;
}

export interface SetupResponse {
  success: boolean;
  message: string;
}

export interface SetupStatus {
  secret_key_set: boolean;
}

export interface SecretKeyRotateResponse {
  success: boolean;
  message: string;
  new_secret_key: string | null;
}

export interface SourceInfo {
  id: string;
  name: string;
  auth_required: boolean;
  auth_set: boolean | null;
}

export interface TargetTestResult {
  ok: boolean;
  error?: string;
}

export interface PlexResourceConnection {
  uri: string;
  local: boolean;
  relay: boolean;
  status: number;
}

export interface PlexResource {
  name: string;
  client_identifier: string;
  connections: PlexResourceConnection[];
  owned: boolean;
  product: string;
  product_version: string;
}

export interface PlexResourcesResponse {
  servers: PlexResource[];
}

export const settingsAPI = {
  getSettings: (signal?: AbortSignal) => apiGet<AppSettings>("/v1/settings/", { signal }),

  // Pre-auth probes (see hooks/useSetupProbes): suppressed from the global
  // unauthorized redirect so guards can branch on a plain 401. The
  // hand-rolled promise caches that used to back these were deleted when
  // the probes migrated to TanStack queries (staleTime Infinity caches
  // the success/snapshot; failures are never data).
  getSettingsProbe: (signal?: AbortSignal) =>
    apiGet<AppSettings>("/v1/settings/", { suppressUnauthorized: true, signal }),

  getSetupStatus: (signal?: AbortSignal) =>
    apiGet<SetupStatus>("/v1/settings/setup-status", {
      suppressUnauthorized: true,
      signal,
    }),
  updateSettings: (input: SettingsUpdate) => apiPut<AppSettings>("/v1/settings/", input),

  setup: (input: SetupRequest) => apiPost<SetupResponse>("/v1/settings/setup", input),

  rotateSecretKey: (input: { new_secret_key?: string } = {}) =>
    apiPost<SecretKeyRotateResponse>("/v1/settings/rotate-secret-key", input),

  getConfiguredTargets: (signal?: AbortSignal) =>
    apiGet<string[]>("/v1/targets/configured", { signal }),

  listTargets: (signal?: AbortSignal) => apiGet<TargetInfo[]>("/v1/targets/", { signal }),

  testTarget: (targetId: string, config: Record<string, string>) =>
    apiPost<TargetTestResult>("/v1/targets/test", { target_id: targetId, config }),

  getPlexResources: () => apiGet<PlexResourcesResponse>("/auth/plex/resources"),

  setupPlexTarget: (serverUrl: string, clientIdentifier: string) =>
    apiPost("/auth/plex/setup", { server_url: serverUrl, client_identifier: clientIdentifier }),

  listSources: () => apiGet<SourceInfo[]>("/v1/sources/"),

  testSource: (sourceId: string, auth: string) =>
    apiPost<TargetTestResult>("/v1/sources/test", { source_id: sourceId, auth }),
};

// Legacy named exports for backward compatibility during migration
export const getSettings = settingsAPI.getSettings;
export const updateSettings = settingsAPI.updateSettings;
export const getConfiguredTargets = settingsAPI.getConfiguredTargets;
export const listTargets = settingsAPI.listTargets;
export const testTarget = settingsAPI.testTarget;
export const getPlexResources = settingsAPI.getPlexResources;
export const setupPlexTarget = settingsAPI.setupPlexTarget;
export const listSources = settingsAPI.listSources;
export const testSource = settingsAPI.testSource;
