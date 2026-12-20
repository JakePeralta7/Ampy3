/**
 * API client for owner-session API-token management (hub ADR 0022).
 *
 * Plaintext is returned only by create/rotate; list views never include it.
 */

import { apiDelete, apiGet, apiPost } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type ApiToken = Schemas["ApiTokenOut"];
export type ApiTokenCreated = Schemas["ApiTokenCreated"];
export type ApiTokenCreateInput = Schemas["ApiTokenCreate"];
export type ApiTokenRotateInput = Schemas["ApiTokenRotate"];

export const apiTokensAPI = {
  list: (signal?: AbortSignal) => apiGet<ApiToken[]>("/v1/tokens", { signal }),

  create: (input: ApiTokenCreateInput) => apiPost<ApiTokenCreated>("/v1/tokens", input),

  rotate: (tokenId: number, input: ApiTokenRotateInput = {}) =>
    apiPost<ApiTokenCreated>(`/v1/tokens/${tokenId}/rotate`, input),

  revoke: (tokenId: number) => apiDelete<void>(`/v1/tokens/${tokenId}`),
};
