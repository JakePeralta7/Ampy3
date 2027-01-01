/**
 * API client for generic integrations and their per-target connections.
 *
 * Wire shapes come from the generated OpenAPI schema so the settings UI stays
 * on the public contract. Secrets are write-only: no response type exposes a
 * secret value, only derivations such as `secrets_set` (per-declared-secret
 * configured flags) and the legacy Dispatch-compatible `token_set`.
 */

import { apiDelete, apiGet, apiPost, apiPut } from "../client";
import type { components } from "../schema";

export type IntegrationOut = components["schemas"]["IntegrationOut"];
export type IntegrationConfigField = components["schemas"]["IntegrationConfigFieldOut"];
export type IntegrationConnection = components["schemas"]["IntegrationConnectionOut"];
export type IntegrationConnectionUpdate = components["schemas"]["IntegrationConnectionUpdate"];
export type IntegrationConnectionTestRequest =
  components["schemas"]["IntegrationConnectionTestRequest"];
export type IntegrationTestResponse = components["schemas"]["IntegrationTestResponse"];
export type IntegrationTestOption = components["schemas"]["IntegrationTestOption"];
export type IntegrationStatusOption = components["schemas"]["IntegrationStatusOption"];
export type IntegrationLastAddRun = components["schemas"]["IntegrationLastAddRun"];
export type IntegrationPreviewResponse = components["schemas"]["IntegrationPreviewResponse"];
export type IntegrationPreviewArtist = components["schemas"]["IntegrationPreviewArtist"];
export type IntegrationPreviewCandidate = components["schemas"]["IntegrationPreviewCandidate"];
export type IntegrationPreviewExample = components["schemas"]["IntegrationPreviewExample"];
export type IntegrationPreviewSortField = "artist" | "tracks" | "playlists";
export type IntegrationPreviewSortOrder = "asc" | "desc";
export interface IntegrationPreviewOptions {
  offset?: number;
  sortBy?: IntegrationPreviewSortField;
  sortOrder?: IntegrationPreviewSortOrder;
  q?: string;
  refresh?: boolean;
}
export type IntegrationPushRequest = components["schemas"]["IntegrationPushRequest"];
export type IntegrationPushSelection = components["schemas"]["IntegrationPushSelection"];
export type IntegrationManagedTask = components["schemas"]["IntegrationManagedTaskOut"];
export type IntegrationPushResponse = components["schemas"]["IntegrationPushResponse"];
export type IntegrationResolveRequest = components["schemas"]["IntegrationResolveRequest"];
export type IntegrationResolveResponse = components["schemas"]["IntegrationResolveResponse"];
export type IntegrationRetryResponse = components["schemas"]["IntegrationRetryResponse"];
export type IntegrationDeleteResponse = components["schemas"]["DeleteResponse"];

function connectionPath(integrationId: string, targetId: string): string {
  return `/v1/integrations/${encodeURIComponent(integrationId)}/connections/${encodeURIComponent(targetId)}`;
}

export const integrationsAPI = {
  listIntegrations: (signal?: AbortSignal) =>
    apiGet<IntegrationOut[]>("/v1/integrations", { signal }),

  listConnections: (integrationId: string, signal?: AbortSignal) =>
    apiGet<IntegrationConnection[]>(
      `/v1/integrations/${encodeURIComponent(integrationId)}/connections`,
      { signal },
    ),

  saveConnection: (integrationId: string, targetId: string, body: IntegrationConnectionUpdate) =>
    apiPut<IntegrationConnection>(connectionPath(integrationId, targetId), body),

  disconnectConnection: (integrationId: string, targetId: string) =>
    apiDelete<IntegrationDeleteResponse>(connectionPath(integrationId, targetId)),

  testConnection: (
    integrationId: string,
    targetId: string,
    config: IntegrationConnectionTestRequest["config"],
  ) =>
    apiPost<IntegrationTestResponse>(`${connectionPath(integrationId, targetId)}/test`, {
      config,
    }),

  previewConnection: (
    integrationId: string,
    targetId: string,
    options: IntegrationPreviewOptions = {},
  ) => {
    const params = new URLSearchParams();
    const offset = options.offset ?? 0;
    if (offset > 0) params.set("offset", String(offset));
    if (options.sortBy && options.sortBy !== "artist") params.set("sort_by", options.sortBy);
    if (options.sortOrder && options.sortOrder !== "asc") {
      params.set("sort_order", options.sortOrder);
    }
    const q = options.q?.trim();
    if (q) params.set("q", q);
    if (options.refresh) params.set("refresh", "true");
    const query = params.toString() ? `?${params.toString()}` : "";
    return apiPost<IntegrationPreviewResponse>(
      `${connectionPath(integrationId, targetId)}/preview${query}`,
      undefined,
      { timeout: 65000 },
    );
  },

  resolveConnection: (
    integrationId: string,
    targetId: string,
    body: IntegrationResolveRequest,
  ) =>
    apiPost<IntegrationResolveResponse>(
      `${connectionPath(integrationId, targetId)}/resolve`,
      body,
    ),

  pushConnection: (
    integrationId: string,
    targetId: string,
    selection?: IntegrationPushSelection[],
  ) =>
    apiPost<IntegrationPushResponse>(
      `${connectionPath(integrationId, targetId)}/push`,
      selection && selection.length > 0 ? { selection } : undefined,
    ),

  retryConnection: (integrationId: string, targetId: string) =>
    apiPost<IntegrationRetryResponse>(`${connectionPath(integrationId, targetId)}/retry`),

  listManagedTasks: (
    integrationId: string,
    targetId: string,
    state?: string | null,
    signal?: AbortSignal,
  ) => {
    const query = new URLSearchParams();
    if (state) query.set("state", state);
    const qs = query.toString();
    return apiGet<IntegrationManagedTask[]>(
      `${connectionPath(integrationId, targetId)}/tasks${qs ? `?${qs}` : ""}`,
      { signal },
    );
  },
};
