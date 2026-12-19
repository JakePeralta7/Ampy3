import { useQuery } from "@tanstack/react-query";
import { Button, type Column, CopyButton, DataTable, Slideover, Tabs } from "@ui";
import { ExternalLink, Loader2, RotateCw } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { toast } from "sonner";
import { QUERY_KEYS } from "../../api/query-keys";
import type { ScheduledSync } from "../../api/schedules";
import type { SyncTracksResponse, TrackDetail } from "../../api/syncs";
import { syncsAPI } from "../../api/syncs";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { useSourceCatalog } from "../../contexts/SourceCatalogContext";
import { getSourceLabel } from "../../lib/presentation";
import { isSafeHttpUrl } from "../../lib/urls";
import { formatDuration } from "../../lib/utils";
import { SyncHistory } from "./SyncHistory";
import { TrackDetailModal } from "./TrackDetailModal";

interface TrackRow {
  _idx: number;
  _detail: TrackDetail | null;
  item_id?: string;
  source_item_id?: string;
  title: string;
  artist_name: string;
  album_name: string;
  duration: number;
  status: "matched" | "unmatched";
}

interface PlaylistDetailsProps {
  sync: ScheduledSync | null;
  isOpen: boolean;
  onClose: () => void;
  playlistDetails: SyncTracksResponse | null;
  loading: boolean;
  error: string | null;
  onRetryDetails?: () => void;
  onMatchTrack: (
    syncId: number,
    trackKey: string,
    input: { title: string; artist_name?: string; album_name?: string },
    targetId?: string,
    sourceItemId?: string,
  ) => Promise<{ matched: boolean; message: string; superseded?: boolean }>;
  matchingTracks?: Set<string>;
  selectedTrackIndex: number | null;
  onTrackSelect: (index: number) => void;
  onTrackClose: () => void;
  activeTab: string;
  onTabChange: (tabId: string) => void;
}

function deriveRows(playlistDetails: SyncTracksResponse, activeTargetId: string): TrackRow[] {
  return playlistDetails.tracks.map((track, idx) => {
    const detail = playlistDetails.track_details?.[idx] ?? null;
    const match = detail?.targets?.find((t) => t.target_id === activeTargetId);
    const source = detail?.source;
    return {
      _idx: idx,
      _detail: detail,
      item_id: match?.item_id,
      source_item_id: source?.item_id ?? undefined,
      title: match?.title ?? source?.title ?? track.title,
      artist_name: match?.artist_name ?? source?.artist_name ?? track.artist_name,
      album_name: match?.album_name ?? source?.album_name ?? track.album_name,
      duration:
        match?.duration ??
        (source?.duration_ms != null ? Math.round(source.duration_ms / 1000) : track.duration),
      status: match ? "matched" : "unmatched",
    };
  });
}

export function PlaylistDetails({
  sync,
  isOpen,
  onClose,
  playlistDetails,
  loading,
  error,
  onRetryDetails,
  onMatchTrack,
  matchingTracks = new Set(),
  selectedTrackIndex,
  onTrackSelect,
  onTrackClose,
  activeTab,
  onTabChange,
}: PlaylistDetailsProps) {
  // Load errors are owned by the inline banner below (with retry). Match
  // outcomes are toasted once by handleMatch. Toasting `error` here too
  // double-reported every match failure (hook error + match message).
  const targetIds = sync?.target_ids ?? [];
  const sourceCatalog = useSourceCatalog();

  const [selectedTab, setSelectedTab] = useState<string>(
    () => activeTab ?? targetIds[0] ?? "history",
  );

  // Sync selectedTab changes to URL
  const handleTabChangeLocal = useCallback(
    (tabId: string) => {
      setSelectedTab(tabId);
      onTabChange(tabId);
    },
    [onTabChange],
  );

  const syncId = sync?.id;
  // Fetch the open URL when tab changes (and it's not "history"). Keyed by
  // (syncId, targetId): a slow response for the previous sync/target can
  // never overwrite the current link, and no stale link shows on switch.
  // Failures stay silent (no link shown), as the old effect behaved.
  const openUrlQuery = useQuery({
    queryKey: QUERY_KEYS.syncOpenUrl(syncId ?? 0, selectedTab),
    queryFn: ({ signal }) => syncsAPI.getSyncOpenUrl(syncId as number, selectedTab, signal),
    enabled: syncId !== undefined && selectedTab !== "history",
  });
  const openUrl =
    openUrlQuery.data && isSafeHttpUrl(openUrlQuery.data.url) ? openUrlQuery.data.url : null;

  // Update local state when URL tab param changes (e.g., browser back/forward)
  useEffect(() => {
    setSelectedTab(activeTab ?? targetIds[0] ?? "history");
  }, [activeTab, targetIds]);

  const handleMatch = useCallback(
    async (
      trackKey: string,
      input: { title: string; artist_name?: string; album_name?: string },
      targetId?: string,
      sourceItemId?: string,
    ) => {
      if (!sync) return;
      const result = await onMatchTrack(sync.id, trackKey, input, targetId, sourceItemId);
      // Superseded (same-track re-match, sync switch, clear): the newer
      // attempt/context owns reporting — never toast a cancellation for it.
      if (result.superseded) return;
      if (result.matched) {
        toast.success(result.message);
      } else {
        toast.error(result.message);
      }
    },
    [onMatchTrack, sync],
  );

  const rows: TrackRow[] = useMemo(() => {
    if (!playlistDetails || selectedTab === "history") return [];
    return deriveRows(playlistDetails, selectedTab);
  }, [playlistDetails, selectedTab]);

  const columns: Column<TrackRow>[] = useMemo(
    () => [
      {
        id: "num",
        header: "#",
        cell: (r: TrackRow) => <span>{r._idx + 1}</span>,
        className: "text-fg-muted text-center text-xs w-10",
        headerClassName: "w-10",
      },
      {
        id: "title",
        header: "Title",
        sortable: true,
        filterable: true,
        cell: (r: TrackRow) => (
          <div className="text-fg">
            <div className="font-medium flex items-center gap-1.5 group">
              {r.title}
              <CopyButton value={r.title} label="title" />
            </div>
            {r.item_id && (
              <div className="text-xs text-fg-muted flex items-center gap-1 group">
                {r.item_id}
                <CopyButton value={r.item_id} label="Library ID" />
              </div>
            )}
          </div>
        ),
      },
      {
        id: "artist",
        header: "Artist",
        sortable: true,
        filterable: true,
        sortValue: (r: TrackRow) => r.artist_name,
        cell: (r: TrackRow) => (
          <span className="text-fg-muted inline-flex items-center gap-1.5 group">
            {r.artist_name || "—"}
            {r.artist_name && <CopyButton value={r.artist_name} label="artist" />}
          </span>
        ),
      },
      {
        id: "album",
        header: "Album",
        sortable: true,
        filterable: true,
        sortValue: (r: TrackRow) => r.album_name,
        cell: (r: TrackRow) => (
          <span className="text-fg-muted inline-flex items-center gap-1.5 group">
            {r.album_name || "—"}
            {r.album_name && <CopyButton value={r.album_name} label="album" />}
          </span>
        ),
      },
      {
        id: "duration",
        header: "Duration",
        sortable: true,
        sortValue: (r: TrackRow) => r.duration,
        cell: (r: TrackRow) => <span className="text-fg-muted">{formatDuration(r.duration)}</span>,
      },
      {
        id: "status",
        header: "Status",
        sortable: true,
        filterable: true,
        sortValue: (r: TrackRow) => r.status,
        cell: (r: TrackRow) => {
          const trackKey = `${selectedTab}-${r.item_id || r.title}-${r._idx}`;
          const isMatching = matchingTracks.has(trackKey);
          return r.status === "matched" ? (
            <span className="text-success-500 font-bold">✓</span>
          ) : (
            <div className="flex items-center gap-1">
              <span className="text-danger-500 font-bold">✗</span>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                icon={<RotateCw size={12} className={isMatching ? "animate-spin" : ""} />}
                onClick={(e) => {
                  e.stopPropagation();
                  handleMatch(
                    trackKey,
                    {
                      title: r.title,
                      artist_name: r.artist_name,
                      album_name: r.album_name || undefined,
                    },
                    selectedTab,
                    r.source_item_id,
                  );
                }}
                disabled={isMatching}
                title="Match"
                aria-label={`Match ${r.title}`}
                className="pointer-coarse:touch-target"
              />
            </div>
          );
        },
      },
    ],
    [handleMatch, matchingTracks, selectedTab],
  );

  if (!isOpen || !sync) {
    return null;
  }

  const tabs = [...targetIds.map((id) => ({ id, label: id })), { id: "history", label: "History" }];

  const subtitle = playlistDetails
    ? `Source: ${getSourceLabel(sync.source, sourceCatalog)}`
    : undefined;

  return (
    <>
      <Slideover
        isOpen={isOpen}
        onClose={onClose}
        title={sync.target_playlist_name}
        subtitle={subtitle}
        size="lg"
      >
        {loading && !playlistDetails && (
          <div className="flex min-h-52 items-center justify-center h-full">
            <p className="text-fg-muted">Loading tracks...</p>
          </div>
        )}

        {error && (
          <div className="mb-4">
            <ErrorBanner error={error} onRetry={onRetryDetails} />
          </div>
        )}

        {playlistDetails && (
          <>
            <Tabs tabs={tabs} activeTab={selectedTab} onChange={handleTabChangeLocal} />

            {selectedTab !== "history" && (
              <>
                <div className="mb-4 flex items-center justify-between">
                  <div>
                    {sync?.status === "running" ? (
                      <p className="text-sm text-fg-muted flex items-center gap-2">
                        <Loader2 size={14} className="animate-spin" />
                        Sync in progress — counts will update when complete
                      </p>
                    ) : (
                      <p className="text-sm text-fg-muted">
                        Matched: {rows.filter((r) => r.status === "matched").length} | Failed:{" "}
                        {rows.filter((r) => r.status === "unmatched").length} | Total: {rows.length}
                      </p>
                    )}
                  </div>
                  {openUrl && (
                    <a
                      href={openUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="pointer-coarse:touch-target flex items-center gap-1.5 rounded bg-accent-500 px-3 py-1.5 text-sm font-medium text-accent-fg transition-colors hover:bg-accent-600"
                      title={`Open in ${selectedTab}`}
                    >
                      Open in {selectedTab}
                      <ExternalLink size={16} />
                    </a>
                  )}
                </div>

                {playlistDetails.tracks.length === 0 ? (
                  <p className="text-fg-muted text-center py-8">No tracks in this playlist</p>
                ) : (
                  <>
                    {loading && <div className="h-1 bg-accent-500/50 animate-pulse rounded-t" />}
                    <DataTable
                      columns={columns}
                      data={rows}
                      keyExtractor={(r) => `${selectedTab}-${r.item_id || r.title}-${r._idx}`}
                      onRowClick={(r) => {
                        if (r._detail) onTrackSelect(r._idx);
                      }}
                      rowClassName={(r) => (r.status === "unmatched" ? "bg-danger-500/5" : "")}
                      renderCard={(r) => {
                        const trackKey = `${selectedTab}-${r.item_id || r.title}-${r._idx}`;
                        const isMatching = matchingTracks.has(trackKey);
                        return (
                          <div className="space-y-1 px-4 py-3">
                            <div className="flex items-start gap-1.5">
                              <span className="text-fg-muted mt-3.5 w-6 shrink-0 text-center text-xs">
                                {r._idx + 1}
                              </span>
                              {r._detail ? (
                                <button
                                  type="button"
                                  onClick={() => onTrackSelect(r._idx)}
                                  className="pointer-coarse:touch-target min-w-0 flex-1 text-start font-medium break-words text-fg"
                                >
                                  {r.title}
                                </button>
                              ) : (
                                <span className="min-w-0 flex-1 font-medium break-words text-fg">
                                  {r.title}
                                </span>
                              )}
                              <CopyButton value={r.title} label="title" className="mt-3" />
                            </div>
                            {r.item_id && (
                              <div className="text-fg-muted flex items-center gap-1 pl-8 text-xs">
                                <span className="break-all">{r.item_id}</span>
                                <CopyButton value={r.item_id} label="Library ID" />
                              </div>
                            )}
                            {/* Labels use fg-muted, not decorative-only fg-subtle, so they meet contrast. */}
                            <dl className="space-y-1 pl-8 text-sm">
                              <div className="flex gap-2">
                                <dt className="w-16 shrink-0 text-fg-muted">Artist</dt>
                                <dd className="text-fg-muted flex min-w-0 items-center gap-1.5">
                                  <span className="break-words">{r.artist_name || "—"}</span>
                                  {r.artist_name && (
                                    <CopyButton value={r.artist_name} label="artist" />
                                  )}
                                </dd>
                              </div>
                              <div className="flex gap-2">
                                <dt className="w-16 shrink-0 text-fg-muted">Album</dt>
                                <dd className="text-fg-muted flex min-w-0 items-center gap-1.5">
                                  <span className="break-words">{r.album_name || "—"}</span>
                                  {r.album_name && (
                                    <CopyButton value={r.album_name} label="album" />
                                  )}
                                </dd>
                              </div>
                              <div className="flex gap-2">
                                <dt className="w-16 shrink-0 text-fg-muted">Duration</dt>
                                <dd className="text-fg-muted">{formatDuration(r.duration)}</dd>
                              </div>
                            </dl>
                            <div className="flex items-center gap-2 pl-8">
                              {r.status === "matched" ? (
                                <span
                                  className="text-success-500 font-bold"
                                  role="img"
                                  aria-label="Matched"
                                >
                                  ✓
                                </span>
                              ) : (
                                <>
                                  <span
                                    className="text-danger-500 font-bold"
                                    role="img"
                                    aria-label="Unmatched"
                                  >
                                    ✗
                                  </span>
                                  <Button
                                    type="button"
                                    variant="ghost"
                                    size="xs"
                                    icon={
                                      <RotateCw
                                        size={12}
                                        className={isMatching ? "animate-spin" : ""}
                                      />
                                    }
                                    onClick={() =>
                                      handleMatch(
                                        trackKey,
                                        {
                                          title: r.title,
                                          artist_name: r.artist_name,
                                          album_name: r.album_name || undefined,
                                        },
                                        selectedTab,
                                        r.source_item_id,
                                      )
                                    }
                                    disabled={isMatching}
                                    title="Match"
                                    aria-label={`Match ${r.title}`}
                                    className="pointer-coarse:touch-target"
                                  />
                                </>
                              )}
                            </div>
                          </div>
                        );
                      }}
                    />
                  </>
                )}
              </>
            )}

            {selectedTab === "history" && <SyncHistory syncId={sync.id} />}
          </>
        )}
      </Slideover>

      <TrackDetailModal
        track={
          selectedTrackIndex != null && playlistDetails?.track_details
            ? (playlistDetails.track_details[selectedTrackIndex] ?? null)
            : null
        }
        index={selectedTrackIndex ?? 0}
        isOpen={selectedTrackIndex != null}
        onClose={onTrackClose}
        targetId={selectedTab !== "history" ? selectedTab : undefined}
      />
    </>
  );
}
