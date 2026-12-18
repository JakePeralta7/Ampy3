/**
 * API client for sync operations.
 *
 * Wire shapes come from the generated OpenAPI schema; only the untyped track
 * lists are narrowed to a UI view model.
 */

import { apiPost, apiRequest } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type MatchTrackInput = Omit<Schemas["MatchTrackInput"], "artist_name"> & {
  /**
   * The backend defaults this to ""; openapi-typescript emits defaulted
   * properties as required, so the facade restores the wire ergonomics.
   */
  artist_name?: string;
};
export type MatchTrackResponse = Schemas["MatchTrackResponse"];
export type UnmatchedTrack = Schemas["UnmatchedTrackOut"];
export type SyncRun = Schemas["SyncRunOut"];
export type SyncDiffItem = Schemas["SyncDiffItem"];
export type SyncDiffResponse = Schemas["SyncDiffResponse"];
export type TargetOpenUrlResponse = Schemas["TargetOpenUrlResponse"];
export type PipelineTaskStatus = Schemas["PipelineTaskStatus"];
export type PipelineTargetStatus = Schemas["PipelineTargetStatus"];
export type PipelineStatusResponse = Schemas["PipelineStatusResponse"];
export type TrackSourceInfo = Schemas["TrackSource"];
export type TrackTargetInfo = Schemas["TrackTarget"];
export type TrackDetail = Schemas["TrackDetail"];

/**
 * Rendered playlist row. The backend serializes these lists as untyped
 * dicts, so the generated schema cannot describe them yet; this is the UI's
 * view model for the fields it renders.
 */
export interface PlaylistTrack {
  item_id?: string;
  title: string;
  artist_name: string;
  album_name: string;
  duration: number;
  status: "matched" | "unmatched";
  match_rate?: string;
}

/**
 * Generated response with the untyped track lists narrowed to the view model
 * the UI renders. Everything else comes from the OpenAPI contract.
 */
export type SyncTracksResponse = Omit<
  Schemas["SyncTracksResponse"],
  "tracks" | "matched_tracks" | "unmatched_tracks"
> & {
  tracks: PlaylistTrack[];
  matched_tracks: PlaylistTrack[];
  unmatched_tracks: PlaylistTrack[];
};

/**
 * Celery status payload: the endpoint has no response model, so it is not in
 * the generated schema.
 */
export interface TaskStatusResponse {
  task_id: string;
  status: string;
  ready: boolean;
  result: unknown;
}
export const syncsAPI = {
  getSyncTracks: (syncId: number, signal?: AbortSignal): Promise<SyncTracksResponse> =>
    apiRequest<SyncTracksResponse>(`/v1/syncs/${syncId}/tracks`, {
      method: "GET",
      signal,
    }),

  matchTrack: (
    syncId: number,
    input: MatchTrackInput,
    targetId?: string,
    itemId?: string,
    signal?: AbortSignal,
  ): Promise<MatchTrackResponse> => {
    const params = new URLSearchParams();
    if (targetId) params.set("target_id", targetId);
    if (itemId) params.set("item_id", itemId);
    const qs = params.toString() ? `?${params.toString()}` : "";
    return apiPost<MatchTrackResponse>(
      `/v1/syncs/${syncId}/match-track${qs}`,
      input,
      signal ? { signal } : undefined,
    );
  },

  getUnmatchedTracks: (limit: number = 50): Promise<UnmatchedTrack[]> =>
    apiRequest<UnmatchedTrack[]>(`/v1/syncs/unmatched-tracks?limit=${limit}`, {
      method: "GET",
    }),

  getSyncHistory: (
    syncId: number,
    options?: { limit?: number; offset?: number },
    signal?: AbortSignal,
  ): Promise<SyncRun[]> => {
    const params = new URLSearchParams();
    if (options?.limit !== undefined) params.set("limit", String(options.limit));
    if (options?.offset !== undefined) params.set("offset", String(options.offset));
    const qs = params.toString() ? `?${params.toString()}` : "";
    return apiRequest<SyncRun[]>(`/v1/syncs/${syncId}/history${qs}`, {
      method: "GET",
      signal,
    });
  },

  getSyncDiff: (
    syncId: number,
    fromRun: number,
    toRun: number,
    signal?: AbortSignal,
  ): Promise<SyncDiffResponse> =>
    apiRequest<SyncDiffResponse>(`/v1/syncs/${syncId}/diff?from_run=${fromRun}&to_run=${toRun}`, {
      method: "GET",
      signal,
    }),

  getTaskStatus: (taskId: string, signal?: AbortSignal): Promise<TaskStatusResponse> =>
    apiRequest<TaskStatusResponse>(`/v1/syncs/status/${taskId}`, { method: "GET", signal }),

  getSyncOpenUrl: (
    syncId: number,
    targetId: string,
    signal?: AbortSignal,
  ): Promise<TargetOpenUrlResponse> =>
    apiRequest<TargetOpenUrlResponse>(
      `/v1/syncs/${syncId}/open-url?target_id=${encodeURIComponent(targetId)}`,
      {
        method: "GET",
        signal,
      },
    ),

  getSyncPipeline: (
    syncId: number,
    runId?: number,
    signal?: AbortSignal,
  ): Promise<PipelineStatusResponse> =>
    apiRequest<PipelineStatusResponse>(
      `/v1/syncs/${syncId}/pipeline${runId !== undefined ? `?run_id=${runId}` : ""}`,
      { method: "GET", signal },
    ),
};
