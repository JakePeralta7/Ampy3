/**
 * API client for scheduled playlist sync endpoints
 */

import { apiDelete, apiGet, apiPost, apiPut } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type ScheduledSync = Schemas["ScheduledSyncOut"];
export type CreateScheduledSyncInput = Schemas["CreateScheduledSyncInput"];
export type UpdateScheduledSyncInput = Schemas["UpdateScheduledSyncInput"];
export type BulkResponse = Schemas["BulkResponse"];

export const scheduledSyncsAPI = {
  listScheduledSyncs: (
    activeOnly: boolean = false,
    signal?: AbortSignal,
  ): Promise<ScheduledSync[]> =>
    apiGet<ScheduledSync[]>(`/v1/schedules/${activeOnly ? "?active_only=true" : ""}`, { signal }),

  getScheduledSync: (syncId: number): Promise<ScheduledSync> =>
    apiGet<ScheduledSync>(`/v1/schedules/${syncId}`),

  createScheduledSync: (input: CreateScheduledSyncInput): Promise<ScheduledSync> =>
    apiPost<ScheduledSync>("/v1/schedules/", input),

  updateScheduledSync: (syncId: number, input: UpdateScheduledSyncInput): Promise<ScheduledSync> =>
    apiPut<ScheduledSync>(`/v1/schedules/${syncId}`, input),

  deleteScheduledSync: (syncId: number): Promise<Schemas["DeleteResponse"]> =>
    apiDelete<Schemas["DeleteResponse"]>(`/v1/schedules/${syncId}`),

  triggerSyncNow: (syncId: number): Promise<Schemas["SyncNowResponse"]> =>
    apiPost<Schemas["SyncNowResponse"]>(`/v1/schedules/${syncId}/sync-now`, {}),

  bulkSyncNow: (ids: number[]): Promise<BulkResponse> =>
    apiPost<BulkResponse>("/v1/schedules/bulk/sync-now", { ids }),

  bulkToggleActive: (ids: number[], isActive: boolean): Promise<BulkResponse> =>
    apiPost<BulkResponse>("/v1/schedules/bulk/toggle-active", { ids, is_active: isActive }),

  bulkDelete: (ids: number[]): Promise<BulkResponse> =>
    apiPost<BulkResponse>("/v1/schedules/bulk/delete", { ids }),
};
