/**
 * API client for runtime application settings.
 */

import { apiGet, apiPost, apiPut } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type AppSettings = Schemas["SettingsOut"];

/**
 * Settings write payload. Omitted fields keep their stored value; for the
 * write-only `oidc_client_secret`, an empty/omitted value keeps the stored
 * secret, a non-empty string replaces it, and explicit `null` clears it.
 * Never send the mask placeholder or a previously rendered secret.
 */
export type SettingsUpdate = Schemas["SettingsUpdate"];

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

export type SetupRequest = Schemas["SetupRequest"];
export type SetupResponse = Schemas["SetupResponse"];
export type SetupStatus = Schemas["SetupStatusResponse"];
export type SecretKeyRotateResponse = Schemas["SecretKeyRotateResponse"];
export type TargetTestResult = Schemas["TargetTestResponse"];

/** Registry metadata for a music source (served dynamically by /v1/sources). */
export interface SourceInfo {
  id: string;
  name: string;
  auth_required: boolean;
  auth_set: boolean | null;
}

export type PlexResourceConnection = Schemas["PlexResourceConnection"];
export type PlexResource = Schemas["PlexResource"];
export type PlexResourcesResponse = Schemas["PlexResourcesResponse"];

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

  rotateSecretKey: (input: Schemas["SecretKeyRotateRequest"] = {}) =>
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
