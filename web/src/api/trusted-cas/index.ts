/**
 * API client for trusted CA certificate settings.
 *
 * Wire shapes come from the generated OpenAPI schema. List responses never
 * include certificate content; detail responses include canonical PEM.
 */

import { apiDelete, apiGet, apiPost } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type TrustedCA = Schemas["TrustedCAOut"];
export type TrustedCADetail = Schemas["TrustedCADetailOut"];
export type TrustedCACreateInput = Schemas["TrustedCACreate"];

const TRUSTED_CAS_PATH = "/v1/settings/trusted-cas";

export const trustedCasAPI = {
  list: (signal?: AbortSignal) => apiGet<TrustedCA[]>(TRUSTED_CAS_PATH, { signal }),

  get: (id: number, signal?: AbortSignal) =>
    apiGet<TrustedCADetail>(`${TRUSTED_CAS_PATH}/${id}`, { signal }),

  create: (input: TrustedCACreateInput) => apiPost<TrustedCA>(TRUSTED_CAS_PATH, input),

  remove: (id: number) => apiDelete<void>(`${TRUSTED_CAS_PATH}/${id}`),
};
