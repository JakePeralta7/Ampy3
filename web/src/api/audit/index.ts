/**
 * API client for audit log endpoints
 */

import { apiGet } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

// Backend schema allows null; the UI renders these as present. Keep the
// narrowing explicit while deriving the rest from the generated schema.
export type AuditLogEntry = Omit<Schemas["AuditLogOut"], "summary" | "created_at"> & {
  summary: string;
  created_at: string;
};

export type AuditLogResponse = Omit<Schemas["AuditLogListResponse"], "logs"> & {
  logs: AuditLogEntry[];
};

export const auditLogsAPI = {
  list: (
    params: { limit?: number; offset?: number; event_type?: string } = {},
    signal?: AbortSignal,
  ): Promise<AuditLogResponse> => {
    const query = new URLSearchParams();
    if (params.limit) query.set("limit", String(params.limit));
    if (params.offset) query.set("offset", String(params.offset));
    if (params.event_type) query.set("event_type", params.event_type);
    const qs = query.toString();
    return apiGet<AuditLogResponse>(`/v1/audit/logs${qs ? `?${qs}` : ""}`, { signal });
  },
};
