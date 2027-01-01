/**
 * Lidarr missing-artists workspace: unmatched local artists classified against
 * Lidarr with summary metrics, search/filter controls, explicit candidate
 * choices for ambiguous names, disabled unsafe rows, a final confirmation
 * dialog and a capped idempotent add run.
 */

import { useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Badge,
  Button,
  buttonVariants,
  Card,
  ConfirmDialog,
  EmptyState,
  Field,
  Input,
  Select,
  Skeleton,
  StatCard,
  StatusBadge,
} from "@ui";
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  CheckCircle2,
  ListMusic,
  RefreshCw,
  UserRound,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import type {
  IntegrationConnection,
  IntegrationPreviewArtist,
  IntegrationPreviewCandidate,
  IntegrationPreviewResponse,
  IntegrationPreviewSortField,
  IntegrationPreviewSortOrder,
} from "../../../api/integrations";
import { QUERY_KEYS } from "../../../api/query-keys";
import {
  useIntegrationConnectionMutations,
  useLidarrPreview,
  useLidarrResolve,
} from "../../../hooks/useIntegrations";
import { getErrorMessage } from "../../../lib/utils";
import { CONNECTION_STATE_TONES, connectionStateLabel } from "../ConnectionStatusBanner";

interface MissingArtistsPanelProps {
  integrationId: string;
  connection: IntegrationConnection;
}

const STATE_BADGES: Record<
  string,
  { label: string; variant: "success" | "warning" | "info" | "neutral" }
> = {
  ready: { label: "Exact match", variant: "success" },
  ambiguous: { label: "Choose match", variant: "warning" },
  low_confidence: { label: "No exact match", variant: "warning" },
  not_found: { label: "No match", variant: "neutral" },
  exists: { label: "Already in Lidarr", variant: "info" },
};

const STATUS_FILTERS = [
  { value: "all", label: "All match states" },
  { value: "ready", label: "Exact match" },
  { value: "ambiguous", label: "Choose match" },
  { value: "low_confidence", label: "No exact match" },
  { value: "not_found", label: "No match" },
  { value: "exists", label: "Already in Lidarr" },
] as const;

function shortMbid(mbid: string): string {
  return mbid.length > 8 ? `${mbid.slice(0, 8)}…` : mbid;
}

function musicBrainzArtistUrl(mbid: string): string | null {
  const value = mbid.trim();
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)) {
    return null;
  }
  return `https://musicbrainz.org/artist/${encodeURIComponent(value.toLowerCase())}`;
}

function MusicBrainzArtistLink({ mbid }: { mbid: string }) {
  const href = musicBrainzArtistUrl(mbid);
  if (!href) return <span className="text-caption text-fg-faint">(MBID {shortMbid(mbid)})</span>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="text-caption text-fg-faint underline decoration-border hover:text-fg-muted"
      title={`Open ${mbid} on MusicBrainz`}
    >
      MBID {shortMbid(mbid)}
    </a>
  );
}

function savedConfigString(connection: IntegrationConnection, key: string): string {
  const value = connection.config?.[key];
  if (value === null || value === undefined) return "";
  return String(value);
}

function candidateLabel(candidate: { artist_name: string; disambiguation?: string | null }) {
  return candidate.disambiguation
    ? `${candidate.artist_name} (${candidate.disambiguation})`
    : candidate.artist_name;
}

function lastAddRunText(connection: IntegrationConnection): string | null {
  const run = connection.last_add_run;
  if (!run) return null;
  const counts = Object.entries(run.counts ?? {})
    .filter(([, count]) => typeof count === "number" && Number.isFinite(count))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, count]) => `${name}: ${count}`);
  return [
    run.run_id != null ? `#${run.run_id}` : null,
    run.state,
    counts.length > 0 ? counts.join(", ") : null,
    run.error_code,
  ]
    .filter(Boolean)
    .join(" · ");
}

function SortHeader({
  field,
  label,
  sortBy,
  sortOrder,
  onSort,
  disabled,
}: {
  field: IntegrationPreviewSortField;
  label: string;
  sortBy: IntegrationPreviewSortField;
  sortOrder: IntegrationPreviewSortOrder;
  onSort: (field: IntegrationPreviewSortField) => void;
  disabled: boolean;
}) {
  const active = sortBy === field;
  const orderLabel = sortOrder === "asc" ? "ascending" : "descending";
  const Icon = active ? (sortOrder === "asc" ? ArrowUp : ArrowDown) : ArrowUpDown;
  return (
    <Button
      type="button"
      variant="ghost"
      size="sm"
      onClick={() => onSort(field)}
      disabled={disabled}
      aria-label={`Sort by ${label.toLowerCase()}${active ? `, currently ${orderLabel}` : ""}`}
      title={`Sort by ${label.toLowerCase()}`}
      className="pointer-coarse:touch-target -ml-2 justify-start gap-1 px-2 text-caption font-medium lg:ml-0"
    >
      {label}
      <Icon size={14} aria-hidden="true" />
    </Button>
  );
}

function PreviewRow({
  row,
  selectedMbid,
  chosenCandidate,
  disabled,
  resolvedCandidates,
  resolveOpen,
  resolveMode,
  resolveMbid,
  resolveTerm,
  resolveBusy,
  resolveError,
  onToggle,
  onChooseCandidate,
  onOpenResolve,
  onCloseResolve,
  onResolveModeChange,
  onResolveMbidChange,
  onResolveTermChange,
  onResolveSubmit,
  onPickResolvedCandidate,
}: {
  row: IntegrationPreviewArtist;
  selectedMbid: string | undefined;
  chosenCandidate: string;
  disabled: boolean;
  resolvedCandidates: IntegrationPreviewCandidate[] | undefined;
  resolveOpen: boolean;
  resolveMode: "mbid" | "term";
  resolveMbid: string;
  resolveTerm: string;
  resolveBusy: boolean;
  resolveError: string | null;
  onToggle: (checked: boolean) => void;
  onChooseCandidate: (foreignArtistId: string) => void;
  onOpenResolve: () => void;
  onCloseResolve: () => void;
  onResolveModeChange: (mode: "mbid" | "term") => void;
  onResolveMbidChange: (value: string) => void;
  onResolveTermChange: (value: string) => void;
  onResolveSubmit: () => void;
  onPickResolvedCandidate: (candidate: IntegrationPreviewCandidate) => void;
}) {
  const badge = STATE_BADGES[row.match_state] ?? {
    label: row.match_state,
    variant: "neutral" as const,
  };
  const candidates = resolvedCandidates ?? row.candidates ?? [];
  const isAmbiguous = row.match_state === "ambiguous" && !resolvedCandidates;
  const exactCandidate = candidates[0];
  const selectedCandidate = isAmbiguous
    ? candidates.find((candidate) => candidate.foreign_artist_id === chosenCandidate)
    : resolvedCandidates
      ? (candidates.find((candidate) => candidate.foreign_artist_id === chosenCandidate) ??
        exactCandidate)
      : exactCandidate;
  const selectable =
    row.match_state === "ready" ||
    (isAmbiguous && chosenCandidate !== "" && selectedCandidate !== undefined) ||
    (Boolean(resolvedCandidates?.length) &&
      chosenCandidate !== "" &&
      selectedCandidate !== undefined);
  const checked = selectable && selectedMbid === selectedCandidate?.foreign_artist_id;
  const checkboxId = `lidarr-select-${row.artist_key.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
  const trackLabel = row.track_count === 1 ? "track" : "tracks";
  const playlistLabel = row.playlist_count === 1 ? "playlist" : "playlists";
  const canResolve = row.match_state !== "exists";

  return (
    <li className="border-t border-border first:border-t-0">
      <div className="flex items-start gap-3 p-4 sm:gap-4">
        <label
          htmlFor={checkboxId}
          className="flex min-h-11 min-w-11 shrink-0 cursor-pointer items-center justify-center rounded-control focus-within:bg-bg-muted"
        >
          <input
            id={checkboxId}
            type="checkbox"
            aria-label={`Select ${row.artist_display}`}
            checked={checked}
            disabled={!selectable || disabled}
            onChange={(event) => onToggle(event.target.checked)}
            className="size-4 accent-accent-500 focus-ring disabled:cursor-not-allowed disabled:opacity-50"
          />
        </label>
        <div className="grid min-w-0 flex-1 gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,14rem)_5.5rem_5.5rem] lg:items-start">
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold break-words text-fg">
                {row.artist_display}
              </span>
              <Badge variant={badge.variant}>{badge.label}</Badge>
            </div>
            {row.message && <p className="text-caption text-fg-muted">{row.message}</p>}
            {row.examples && row.examples.length > 0 && (
              <div className="space-y-0.5">
                <p className="text-caption font-medium text-fg-faint">Seen in</p>
                <ul className="space-y-0.5 text-caption text-fg-muted">
                  {row.examples.slice(0, 3).map((example, index) => {
                    const track = example.track_title || "Unknown track";
                    const playlist = example.playlist_name || "Unknown playlist";
                    return (
                      <li
                        key={`${example.sync_id ?? "sync"}-${index}`}
                        className="truncate"
                        title={`${track} — ${playlist}`}
                      >
                        <span className="text-fg-muted">{track}</span>
                        <span className="text-fg-faint"> · </span>
                        <span className="text-fg-faint">{playlist}</span>
                      </li>
                    );
                  })}
                </ul>
              </div>
            )}
            {canResolve && (
              <div className="pt-1">
                {!resolveOpen ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={onOpenResolve}
                    disabled={disabled || resolveBusy}
                    className="pointer-coarse:touch-target -ml-2 px-2"
                  >
                    Resolve
                  </Button>
                ) : (
                  <div className="space-y-2 rounded-control border border-border bg-bg-muted/20 p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-caption font-medium text-fg-muted">Manual resolve</span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={onCloseResolve}
                        disabled={resolveBusy}
                        className="pointer-coarse:touch-target ml-auto px-2"
                      >
                        Close
                      </Button>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      <Button
                        type="button"
                        variant={resolveMode === "mbid" ? "secondary" : "ghost"}
                        size="sm"
                        onClick={() => onResolveModeChange("mbid")}
                        disabled={resolveBusy}
                        className="pointer-coarse:touch-target"
                      >
                        MusicBrainz ID
                      </Button>
                      <Button
                        type="button"
                        variant={resolveMode === "term" ? "secondary" : "ghost"}
                        size="sm"
                        onClick={() => onResolveModeChange("term")}
                        disabled={resolveBusy}
                        className="pointer-coarse:touch-target"
                      >
                        Search term
                      </Button>
                    </div>
                    {resolveMode === "mbid" ? (
                      <Field label="MusicBrainz artist ID" htmlFor={`resolve-mbid-${checkboxId}`}>
                        <Input
                          id={`resolve-mbid-${checkboxId}`}
                          value={resolveMbid}
                          onChange={(e) => onResolveMbidChange(e.target.value)}
                          placeholder="UUID or lidarr:<mbid>"
                          disabled={resolveBusy}
                          autoCapitalize="none"
                          autoCorrect="off"
                          spellCheck={false}
                        />
                      </Field>
                    ) : (
                      <Field label="Search term" htmlFor={`resolve-term-${checkboxId}`}>
                        <Input
                          id={`resolve-term-${checkboxId}`}
                          value={resolveTerm}
                          onChange={(e) => onResolveTermChange(e.target.value)}
                          placeholder="Artist name"
                          disabled={resolveBusy}
                        />
                      </Field>
                    )}
                    <div className="flex flex-wrap items-center gap-2">
                      <Button
                        type="button"
                        variant="secondary"
                        size="sm"
                        onClick={onResolveSubmit}
                        disabled={
                          resolveBusy ||
                          (resolveMode === "mbid"
                            ? resolveMbid.trim() === ""
                            : resolveTerm.trim() === "")
                        }
                        className="pointer-coarse:touch-target"
                      >
                        {resolveBusy ? "Resolving…" : "Resolve"}
                      </Button>
                      <span className="text-caption text-fg-faint">
                        Read-only lookup; no artists are added.
                      </span>
                    </div>
                    {resolveError && (
                      <Alert variant="warning">
                        <p className="text-sm">{resolveError}</p>
                      </Alert>
                    )}
                    {resolvedCandidates && (
                      <div className="space-y-1">
                        <p className="text-caption font-medium text-fg-muted">
                          {resolvedCandidates.length === 0
                            ? "No candidates returned."
                            : "Select a candidate (fills selection only):"}
                        </p>
                        {resolvedCandidates.length > 0 && (
                          <ul className="space-y-1">
                            {resolvedCandidates.map((candidate) => {
                              const selected = chosenCandidate === candidate.foreign_artist_id;
                              return (
                                <li key={candidate.foreign_artist_id}>
                                  <button
                                    type="button"
                                    onClick={() => onPickResolvedCandidate(candidate)}
                                    disabled={resolveBusy}
                                    className={`flex w-full items-start gap-2 rounded-control border px-2 py-2 text-left text-sm focus-ring ${
                                      selected
                                        ? "border-accent-500 bg-accent-500/10"
                                        : "border-border bg-bg-surface"
                                    }`}
                                  >
                                    <span className="min-w-0 flex-1 break-words">
                                      <span className="font-medium text-fg">
                                        {candidate.artist_name}
                                      </span>
                                      {candidate.disambiguation ? (
                                        <span className="text-fg-muted">
                                          {" "}
                                          ({candidate.disambiguation})
                                        </span>
                                      ) : null}
                                      {candidate.in_lidarr ? (
                                        <span className="ml-2 text-caption text-fg-faint">
                                          Already in Lidarr
                                        </span>
                                      ) : null}
                                    </span>
                                    <MusicBrainzArtistLink mbid={candidate.foreign_artist_id} />
                                  </button>
                                </li>
                              );
                            })}
                          </ul>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
          <div className="min-w-0">
            {isAmbiguous ? (
              <div className="space-y-1">
                <span className="block text-caption font-medium text-fg-muted">Lidarr match</span>
                <Select
                  aria-label={`Lidarr match for ${row.artist_display}`}
                  value={chosenCandidate}
                  onChange={(event) => onChooseCandidate(event.target.value)}
                  disabled={disabled}
                >
                  <option value="">Choose match</option>
                  {candidates.map((candidate) => (
                    <option key={candidate.foreign_artist_id} value={candidate.foreign_artist_id}>
                      {candidateLabel(candidate)}
                    </option>
                  ))}
                </Select>
                {chosenCandidate ? <MusicBrainzArtistLink mbid={chosenCandidate} /> : null}
              </div>
            ) : selectedCandidate ? (
              <div className="space-y-1">
                <span className="block text-caption font-medium text-fg-muted">Lidarr match</span>
                <p className="text-sm break-words text-fg">
                  {selectedCandidate.artist_name}{" "}
                  <MusicBrainzArtistLink mbid={selectedCandidate.foreign_artist_id} />
                </p>
                {resolvedCandidates && resolvedCandidates.length > 1 && (
                  <p className="text-caption text-fg-faint">Resolved candidate selected.</p>
                )}
              </div>
            ) : (
              <span className="text-sm text-fg-faint">—</span>
            )}
          </div>
          <div className="flex items-center justify-between gap-2 border-t border-border/60 pt-2 lg:block lg:border-0 lg:pt-0">
            <span className="text-caption font-medium text-fg-muted lg:hidden">Tracks</span>
            <span
              role="note"
              className="text-sm tabular-nums text-fg"
              title={`${row.track_count} ${trackLabel}`}
              aria-label={`${row.track_count} ${trackLabel}`}
            >
              {row.track_count}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2 border-t border-border/60 pt-2 lg:block lg:border-0 lg:pt-0">
            <span className="text-caption font-medium text-fg-muted lg:hidden">Playlists</span>
            <span
              role="note"
              className="text-sm tabular-nums text-fg"
              title={`${row.playlist_count} ${playlistLabel}`}
              aria-label={`${row.playlist_count} ${playlistLabel}`}
            >
              {row.playlist_count}
            </span>
          </div>
        </div>
      </div>
    </li>
  );
}

export function LidarrMissingArtistsPanel({ integrationId, connection }: MissingArtistsPanelProps) {
  const queryClient = useQueryClient();
  const previewMutation = useLidarrPreview(integrationId);
  const resolveMutation = useLidarrResolve(integrationId);
  const { push } = useIntegrationConnectionMutations(integrationId);
  const [result, setResult] = useState<IntegrationPreviewResponse | null>(null);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [resolvedCandidates, setResolvedCandidates] = useState<
    Record<string, IntegrationPreviewCandidate[]>
  >({});
  const [resolveOpenKey, setResolveOpenKey] = useState<string | null>(null);
  const [resolveMode, setResolveMode] = useState<"mbid" | "term">("mbid");
  const [resolveMbid, setResolveMbid] = useState("");
  const [resolveTerm, setResolveTerm] = useState("");
  const [resolveBusyKey, setResolveBusyKey] = useState<string | null>(null);
  const [resolveErrors, setResolveErrors] = useState<Record<string, string | null>>({});
  const [loading, setLoading] = useState(true);
  const [pushing, setPushing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [offset, setOffset] = useState(0);
  const [sortBy, setSortBy] = useState<IntegrationPreviewSortField>("artist");
  const [sortOrder, setSortOrder] = useState<IntegrationPreviewSortOrder>("asc");
  const generation = useRef(0);
  const lastConnectionKey = useRef<string | null>(null);
  const lastQueryKey = useRef<string | null>(null);
  const debounceRef = useRef<number | null>(null);
  const refreshButtonRef = useRef<HTMLButtonElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const loadingStatusRef = useRef<HTMLDivElement>(null);
  const pageRangeRef = useRef<HTMLParagraphElement>(null);
  const summaryStatusRef = useRef<HTMLParagraphElement>(null);
  const retryButtonRef = useRef<HTMLButtonElement>(null);
  const retryFocusPending = useRef(false);
  const pageFocusPending = useRef(false);
  const errorFocusPending = useRef(false);
  const searchFocusPending = useRef(false);

  const savedBaseUrl = savedConfigString(connection, "base_url") || connection.base_url || "";
  const connectionKey = [
    connection.revision,
    connection.state,
    connection.enabled,
    connection.configured,
    savedBaseUrl,
    JSON.stringify(connection.secrets_set ?? {}),
  ].join("|");
  const interactionDisabled = pushing;

  const loadPreview = async (
    nextOffset = offset,
    options: {
      refresh?: boolean;
      sortBy?: IntegrationPreviewSortField;
      sortOrder?: IntegrationPreviewSortOrder;
      q?: string;
    } = {},
  ) => {
    generation.current += 1;
    const requestGeneration = generation.current;
    const requestSortBy = options.sortBy ?? sortBy;
    const requestSortOrder = options.sortOrder ?? sortOrder;
    const requestQuery = options.q ?? debouncedQuery;
    setError(null);
    setSuccessMessage(null);
    setResult(null);
    setSelected({});
    setChosen({});
    setResolvedCandidates({});
    setResolveOpenKey(null);
    setResolveMbid("");
    setResolveTerm("");
    setResolveErrors({});
    setConfirmOpen(false);
    setLoading(true);
    try {
      const preview = await previewMutation.mutateAsync({
        targetId: connection.target_id,
        offset: nextOffset,
        sortBy: requestSortBy,
        sortOrder: requestSortOrder,
        q: requestQuery.trim() || undefined,
        refresh: options.refresh ?? false,
      });
      if (requestGeneration !== generation.current) return;
      setResult(preview);
      setOffset(preview.offset);
    } catch (err) {
      if (requestGeneration !== generation.current) return;
      const restoreFocus = pageFocusPending.current;
      pageFocusPending.current = false;
      if (restoreFocus) errorFocusPending.current = true;
      setError(getErrorMessage(err, "Failed to load unmatched artists from Lidarr"));
    } finally {
      if (requestGeneration === generation.current) setLoading(false);
    }
  };

  // Auto-load whenever the saved connection becomes ready or changes
  // (save/reload/disconnect/base-URL change). Any in-flight request from the
  // previous connection is ignored by the generation guard.
  // biome-ignore lint/correctness/useExhaustiveDependencies: connectionKey captures connection changes; loadPreview uses the latest render closure
  useEffect(() => {
    if (lastConnectionKey.current === connectionKey) return;
    lastConnectionKey.current = connectionKey;
    pageFocusPending.current = false;
    errorFocusPending.current = false;
    searchFocusPending.current = false;
    setSearchQuery("");
    setDebouncedQuery("");
    setStatusFilter("all");
    setSortBy("artist");
    setSortOrder("asc");
    setOffset(0);
    lastQueryKey.current = "";
    void loadPreview(0, { sortBy: "artist", sortOrder: "asc", q: "" });
  }, [connectionKey]);

  useEffect(() => {
    if (debounceRef.current) window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => {
      setDebouncedQuery(searchQuery.trim());
      debounceRef.current = null;
    }, 300);
    return () => {
      if (debounceRef.current) window.clearTimeout(debounceRef.current);
    };
  }, [searchQuery]);

  // Server-side name search (debounced). Reset to the first page and clear
  // page-level status filter when q changes to avoid a confusing empty state.
  // biome-ignore lint/correctness/useExhaustiveDependencies: loadPreview uses latest render closure; connection changes are handled above
  useEffect(() => {
    if (lastConnectionKey.current !== connectionKey) return;
    if (lastQueryKey.current === debouncedQuery) return;
    lastQueryKey.current = debouncedQuery;
    pageFocusPending.current = false;
    setStatusFilter("all");
    setOffset(0);
    void loadPreview(0, { q: debouncedQuery });
  }, [debouncedQuery, connectionKey]);

  useEffect(() => {
    if (interactionDisabled) setConfirmOpen(false);
  }, [interactionDisabled]);

  useEffect(() => {
    if (successMessage) refreshButtonRef.current?.focus();
  }, [successMessage]);

  useEffect(() => {
    if (loading && retryFocusPending.current) {
      retryFocusPending.current = false;
      loadingStatusRef.current?.focus();
    }
  }, [loading]);

  useEffect(() => {
    if (loading || !result || !pageFocusPending.current) return;
    pageFocusPending.current = false;
    const target = pageRangeRef.current ?? summaryStatusRef.current ?? refreshButtonRef.current;
    target?.focus();
  }, [loading, result]);

  useEffect(() => {
    if (loading || !error || !errorFocusPending.current) return;
    errorFocusPending.current = false;
    retryButtonRef.current?.focus();
  }, [loading, error]);

  useEffect(() => {
    if (loading || !searchFocusPending.current) return;
    searchFocusPending.current = false;
    searchInputRef.current?.focus();
  }, [loading, result]);

  const handleRefresh = () => {
    void loadPreview(offset, { refresh: true, q: debouncedQuery });
    void queryClient.invalidateQueries({
      queryKey: QUERY_KEYS.integrationConnections(integrationId),
    });
  };

  const handlePageChange = (nextOffset: number) => {
    if (loading || pushing || nextOffset < 0) return;
    retryFocusPending.current = true;
    pageFocusPending.current = true;
    setStatusFilter("all");
    setOffset(nextOffset);
    void loadPreview(nextOffset, { q: debouncedQuery });
  };

  const handleSort = (field: IntegrationPreviewSortField) => {
    if (loading || pushing) return;
    const nextOrder: IntegrationPreviewSortOrder =
      sortBy === field && sortOrder === "asc" ? "desc" : "asc";
    retryFocusPending.current = true;
    pageFocusPending.current = true;
    setStatusFilter("all");
    setSortBy(field);
    setSortOrder(nextOrder);
    setOffset(0);
    void loadPreview(0, { sortBy: field, sortOrder: nextOrder, q: debouncedQuery });
  };

  const items = result?.items ?? [];
  const totalUnmatchedCount = result?.unmatched_count ?? 0;
  const matchingSearchCount = result?.filtered_unmatched_count ?? totalUnmatchedCount;
  const activeQuery = (result?.q ?? debouncedQuery).trim();
  const readyCount = useMemo(
    () => items.filter((row) => row.match_state === "ready").length,
    [items],
  );

  // Status filter is page-level only; artist-name search is server-side.
  const filteredItems = useMemo(() => {
    return items.filter((row) => {
      if (statusFilter !== "all" && row.match_state !== statusFilter) return false;
      return true;
    });
  }, [items, statusFilter]);

  const filteredReadyCount = filteredItems.filter((row) => row.match_state === "ready").length;
  const selectedCount = Object.keys(selected).length;
  const filtersActive = activeQuery !== "" || statusFilter !== "all";

  const handleToggle = (row: IntegrationPreviewArtist, checked: boolean) => {
    if (interactionDisabled) return;
    const resolved = resolvedCandidates[row.artist_key];
    const candidates = resolved ?? row.candidates ?? [];
    const mbid =
      row.match_state === "ambiguous" && !resolved
        ? chosen[row.artist_key]
        : chosen[row.artist_key] || candidates[0]?.foreign_artist_id;
    if (!mbid) return;
    setSelected((prev) => {
      const next = { ...prev };
      if (checked) next[row.artist_key] = mbid;
      else delete next[row.artist_key];
      return next;
    });
  };

  const handleChooseCandidate = (row: IntegrationPreviewArtist, foreignArtistId: string) => {
    if (interactionDisabled) return;
    setChosen((prev) => ({ ...prev, [row.artist_key]: foreignArtistId }));
    setSelected((prev) => {
      if (!(row.artist_key in prev)) return prev;
      const next = { ...prev };
      if (foreignArtistId) next[row.artist_key] = foreignArtistId;
      else delete next[row.artist_key];
      return next;
    });
  };

  const handleOpenResolve = (row: IntegrationPreviewArtist) => {
    if (interactionDisabled) return;
    setResolveOpenKey(row.artist_key);
    setResolveMode("mbid");
    setResolveMbid("");
    setResolveTerm(row.artist_display);
    setResolveErrors((prev) => ({ ...prev, [row.artist_key]: null }));
  };

  const handleCloseResolve = (artistKey: string) => {
    if (resolveBusyKey === artistKey) return;
    setResolveOpenKey((prev) => (prev === artistKey ? null : prev));
    setResolveErrors((prev) => ({ ...prev, [artistKey]: null }));
  };

  const handleResolveSubmit = async (row: IntegrationPreviewArtist) => {
    if (interactionDisabled || resolveBusyKey) return;
    const mbid = resolveMbid.trim();
    const term = resolveTerm.trim();
    const body =
      resolveMode === "mbid"
        ? { artist_key: row.artist_key, foreign_artist_id: mbid }
        : { artist_key: row.artist_key, term };
    if ((resolveMode === "mbid" && !mbid) || (resolveMode === "term" && !term)) return;

    setResolveBusyKey(row.artist_key);
    setResolveErrors((prev) => ({ ...prev, [row.artist_key]: null }));
    try {
      const response = await resolveMutation.mutateAsync({
        targetId: connection.target_id,
        body,
      });
      const candidates = response.candidates ?? [];
      setResolvedCandidates((prev) => ({ ...prev, [row.artist_key]: candidates }));
      // Fill existing selection only: pick a candidate but do not auto-check/push.
      if (candidates.length === 1) {
        setChosen((prev) => ({ ...prev, [row.artist_key]: candidates[0].foreign_artist_id }));
      } else {
        // Keep any existing chosen value if it is still present; otherwise clear.
        setChosen((prev) => {
          const current = prev[row.artist_key];
          if (current && candidates.some((c) => c.foreign_artist_id === current)) return prev;
          const next = { ...prev };
          delete next[row.artist_key];
          return next;
        });
        setSelected((prev) => {
          if (!(row.artist_key in prev)) return prev;
          const current = prev[row.artist_key];
          if (current && candidates.some((c) => c.foreign_artist_id === current)) return prev;
          const next = { ...prev };
          delete next[row.artist_key];
          return next;
        });
      }
    } catch (err) {
      setResolveErrors((prev) => ({
        ...prev,
        [row.artist_key]: getErrorMessage(err, "Failed to resolve artist in Lidarr"),
      }));
    } finally {
      setResolveBusyKey((prev) => (prev === row.artist_key ? null : prev));
    }
  };

  const handlePickResolvedCandidate = (
    row: IntegrationPreviewArtist,
    candidate: IntegrationPreviewCandidate,
  ) => {
    if (interactionDisabled) return;
    setChosen((prev) => ({ ...prev, [row.artist_key]: candidate.foreign_artist_id }));
    // Fill existing selection only; do not auto-check. Keep checkbox state if already selected.
    setSelected((prev) => {
      if (!(row.artist_key in prev)) return prev;
      return { ...prev, [row.artist_key]: candidate.foreign_artist_id };
    });
  };

  const handleSelectExactMatches = () => {
    if (interactionDisabled) return;
    setSelected((prev) => {
      const next = { ...prev };
      for (const row of filteredItems) {
        if (row.match_state !== "ready") continue;
        const mbid = (row.candidates ?? [])[0]?.foreign_artist_id;
        if (mbid) next[row.artist_key] = mbid;
      }
      return next;
    });
  };

  const handleClearSelection = () => {
    if (interactionDisabled) return;
    setSelected({});
    refreshButtonRef.current?.focus();
  };

  const handleClearFilters = () => {
    if (debounceRef.current) {
      window.clearTimeout(debounceRef.current);
      debounceRef.current = null;
    }
    searchFocusPending.current = true;
    setSearchQuery("");
    setDebouncedQuery("");
    setStatusFilter("all");
    if (searchInputRef.current) {
      searchInputRef.current.focus();
      // Keep pending when clearing an active server query: the debouncedQuery
      // change triggers a reload cycle that unmounts the input.
      if (debouncedQuery === "") {
        searchFocusPending.current = false;
      }
    }
  };

  const handleCancelQueuedState = () => {
    setSuccessMessage(null);
    refreshButtonRef.current?.focus();
  };

  const handleConfirmAdd = async () => {
    setConfirmOpen(false);
    if (interactionDisabled) return;
    setError(null);
    const selection = Object.entries(selected).map(([artist_key, foreign_artist_id]) => ({
      artist_key,
      foreign_artist_id,
    }));
    if (selection.length === 0) return;
    setPushing(true);
    try {
      await push.mutateAsync({ targetId: connection.target_id, selection });
      toast.success(
        `Queued ${selection.length} ${selection.length === 1 ? "artist" : "artists"} to add to Lidarr`,
      );
      setResult(null);
      setSelected({});
      setChosen({});
      setResolvedCandidates({});
      setResolveOpenKey(null);
      setResolveErrors({});
      setOffset(0);
      setSuccessMessage(
        `Queued ${selection.length} ${selection.length === 1 ? "artist" : "artists"} to add to Lidarr. Lidarr will process the request in the background; refresh to see what remains.`,
      );
    } catch (err) {
      setError(getErrorMessage(err, "Failed to add artists to Lidarr"));
    } finally {
      setPushing(false);
    }
  };

  const rootFolder = savedConfigString(connection, "root_folder_path") || "the saved root folder";
  const qualityProfile = savedConfigString(connection, "quality_profile_id") || "saved";
  const metadataProfile = savedConfigString(connection, "metadata_profile_id") || "saved";
  const confirmMessage = `Root folder: ${rootFolder}; quality profile: #${qualityProfile}; metadata profile: #${metadataProfile}. This adds artists only. Files are downloaded only if you enabled Start search for missing albums.`;
  const lastRun = lastAddRunText(connection);
  const pageOffset = result?.offset ?? offset;
  const pageSize = result?.page_size ?? 20;
  const outOfRange = Boolean(result && matchingSearchCount > 0 && items.length === 0);
  const pageStart = items.length > 0 ? pageOffset + 1 : 0;
  const pageEnd = items.length > 0 ? pageOffset + items.length : 0;
  const hasPreviousPage = pageOffset > 0;
  const hasNextPage = Boolean(result?.truncated);
  const showPageRange = Boolean(result && items.length > 0 && (result.truncated || pageOffset > 0));
  const showPager = !outOfRange && (hasPreviousPage || hasNextPage);

  return (
    <div className="space-y-6">
      <Card variant="bordered" padding="md">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 space-y-1">
            <p className="text-label text-fg-muted">Lidarr server</p>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium break-all text-fg">
                {savedBaseUrl || "Lidarr"}
              </span>
              <StatusBadge
                status={connection.state || "unknown"}
                label={connectionStateLabel(connection.state || "unknown")}
                toneMap={CONNECTION_STATE_TONES}
              />
            </div>
            {lastRun && <p className="text-caption text-fg-muted">Last add run: {lastRun}</p>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              ref={refreshButtonRef}
              type="button"
              variant="secondary"
              icon={<RefreshCw size={14} />}
              onClick={handleRefresh}
              disabled={loading || pushing}
              className="pointer-coarse:touch-target"
              title={
                pushing
                  ? "Adding selected artists to Lidarr"
                  : "Reload unmatched artists and connection status from Lidarr"
              }
            >
              {loading ? "Loading…" : "Refresh"}
            </Button>
            <Link
              to="/settings/connections"
              className={buttonVariants({
                variant: "ghost",
                size: "md",
                className: "pointer-coarse:touch-target",
              })}
            >
              Lidarr settings
            </Link>
          </div>
        </div>
      </Card>

      {error && (
        <Alert variant="error" role="alert" className="flex items-center gap-3">
          <AlertCircle className="h-5 w-5 shrink-0" aria-hidden="true" />
          <p className="flex-1 text-sm">{error}</p>
          {!result && !loading && !pushing && (
            <Button
              ref={retryButtonRef}
              type="button"
              variant="ghost"
              size="sm"
              className="pointer-coarse:touch-target"
              onClick={() => {
                retryFocusPending.current = true;
                pageFocusPending.current = true;
                void loadPreview();
              }}
            >
              Retry
            </Button>
          )}
        </Alert>
      )}

      {successMessage && (
        <Alert variant="success" role="status" className="flex items-start gap-2">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          <div className="flex-1 space-y-1 text-sm">
            <p>{successMessage}</p>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="pointer-coarse:touch-target"
            onClick={handleCancelQueuedState}
          >
            Dismiss
          </Button>
        </Alert>
      )}

      {loading && (
        <div
          ref={loadingStatusRef}
          tabIndex={-1}
          className="space-y-4 rounded-md focus-ring"
          role="status"
          aria-label="Finding unmatched artists in Lidarr"
        >
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            {[0, 1, 2, 3].map((key) => (
              <Skeleton key={key} className="h-24" />
            ))}
          </div>
          <Skeleton className="h-16" />
          <div className="space-y-2">
            <Skeleton className="h-14" />
            <Skeleton className="h-14" />
            <Skeleton className="h-14" />
          </div>
        </div>
      )}

      {!loading && result && (
        <>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="Total unmatched"
              value={totalUnmatchedCount}
              hint="All synced playlists"
              icon={<UserRound size={18} aria-hidden="true" />}
              iconClassName="bg-accent-50 text-accent-700"
            />
            <StatCard
              label="Matching search"
              value={matchingSearchCount}
              hint={activeQuery ? `Name contains “${activeQuery}”` : "No name filter"}
              icon={<ListMusic size={18} aria-hidden="true" />}
              iconClassName="bg-bg-muted text-fg-muted"
            />
            <StatCard
              label="Ready to add"
              value={readyCount}
              hint="On this page"
              icon={<CheckCircle2 size={18} aria-hidden="true" />}
              iconClassName="bg-success-500/10 text-success-500"
            />
            <StatCard
              label="Already in Lidarr"
              value={result.already_in_lidarr_count}
              hint="On this page"
              icon={<AlertCircle size={18} aria-hidden="true" />}
            />
          </div>

          {showPageRange && (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Alert variant="warning" role="status" className="min-w-0 flex-1">
                <p ref={pageRangeRef} tabIndex={-1} className="text-sm focus-ring">
                  Showing {pageStart}–{pageEnd} of {matchingSearchCount}{" "}
                  {activeQuery ? `artists matching “${activeQuery}”` : "unmatched artists"}.
                  {activeQuery && ` (${totalUnmatchedCount} total unmatched)`}
                </p>
              </Alert>
              {showPager && (
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => handlePageChange(Math.max(0, pageOffset - pageSize))}
                    disabled={!hasPreviousPage || loading || pushing}
                    className="pointer-coarse:touch-target"
                  >
                    Previous
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => handlePageChange(pageOffset + pageSize)}
                    disabled={!hasNextPage || loading || pushing}
                    className="pointer-coarse:touch-target"
                  >
                    Next
                  </Button>
                </div>
              )}
            </div>
          )}

          {outOfRange ? (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <Alert variant="warning" role="status" className="min-w-0 flex-1">
                <p ref={pageRangeRef} tabIndex={-1} className="text-sm focus-ring">
                  No unmatched artists are on this page. Return to the first page or refresh the
                  listing.
                  {activeQuery && ` Current name filter: “${activeQuery}”.`}
                </p>
              </Alert>
              <Button
                type="button"
                variant="secondary"
                size="sm"
                onClick={() => handlePageChange(0)}
                disabled={loading || pushing}
                className="pointer-coarse:touch-target"
              >
                Go to first page
              </Button>
            </div>
          ) : items.length === 0 ? (
            <EmptyState
              icon={
                activeQuery ? (
                  <UserRound size={20} aria-hidden="true" />
                ) : (
                  <CheckCircle2 size={20} aria-hidden="true" />
                )
              }
              title={activeQuery ? "No artists match this search" : "No unmatched artists found"}
              description={
                activeQuery
                  ? `No unmatched artist names contain “${activeQuery}”. Clear the search to see all unmatched artists.`
                  : "Run a sync or review unmatched tracks first."
              }
              action={
                activeQuery ? (
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={handleClearFilters}
                    className="pointer-coarse:touch-target"
                  >
                    Clear search
                  </Button>
                ) : undefined
              }
            />
          ) : (
            <Card variant="bordered" padding="none">
              <div className="border-b border-border p-4">
                <div className="flex flex-col gap-3 lg:flex-row lg:items-end lg:justify-between">
                  <div className="grid gap-3 sm:grid-cols-[minmax(0,18rem)_minmax(0,13rem)]">
                    <Field
                      id="missing-artists-search"
                      label="Search artist name"
                      hint="Server search (debounced)"
                    >
                      <Input
                        ref={searchInputRef}
                        type="search"
                        value={searchQuery}
                        onChange={(event) => setSearchQuery(event.target.value)}
                        placeholder="Filter by artist name"
                      />
                    </Field>
                    <Field
                      id="missing-artists-status"
                      label="Match status (this page)"
                      hint="Page-level filter only"
                    >
                      <Select
                        value={statusFilter}
                        onChange={(event) => setStatusFilter(event.target.value)}
                      >
                        {STATUS_FILTERS.map((option) => (
                          <option key={option.value} value={option.value}>
                            {option.label}
                          </option>
                        ))}
                      </Select>
                    </Field>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={handleSelectExactMatches}
                      disabled={filteredReadyCount === 0 || interactionDisabled}
                      className="pointer-coarse:touch-target"
                    >
                      Select exact matches
                    </Button>
                  </div>
                </div>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-bg-muted/30 px-4 py-2.5">
                <p
                  ref={summaryStatusRef}
                  tabIndex={-1}
                  className="text-sm text-fg-muted focus-ring"
                  role="status"
                >
                  {totalUnmatchedCount} total unmatched{" "}
                  {totalUnmatchedCount === 1 ? "artist" : "artists"}
                  {activeQuery ? ` · ${matchingSearchCount} matching search` : ""} · {items.length}{" "}
                  on this page
                </p>
                {filtersActive && (
                  <p className="text-caption text-fg-muted">
                    {statusFilter !== "all"
                      ? `Showing ${filteredItems.length} of ${items.length} on this page (status filter)`
                      : activeQuery
                        ? `Name filter: “${activeQuery}”`
                        : null}
                  </p>
                )}
              </div>

              {filteredItems.length === 0 ? (
                <EmptyState
                  className="m-4"
                  title="No artists match your filters"
                  description="Clear the name search or choose a different page-level match status."
                  action={
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={handleClearFilters}
                      className="pointer-coarse:touch-target"
                    >
                      Clear filters
                    </Button>
                  }
                />
              ) : (
                <>
                  <div className="flex items-center gap-3 border-b border-border bg-bg-muted/20 px-4 py-2 sm:gap-4">
                    <span className="min-w-11 shrink-0" aria-hidden="true" />
                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1 lg:grid lg:grid-cols-[minmax(0,1fr)_minmax(0,14rem)_5.5rem_5.5rem] lg:gap-3">
                      <SortHeader
                        field="artist"
                        label="Artist"
                        sortBy={sortBy}
                        sortOrder={sortOrder}
                        onSort={handleSort}
                        disabled={loading || pushing}
                      />
                      <span className="hidden text-caption font-medium text-fg-muted lg:block">
                        Lidarr match
                      </span>
                      <SortHeader
                        field="tracks"
                        label="Tracks"
                        sortBy={sortBy}
                        sortOrder={sortOrder}
                        onSort={handleSort}
                        disabled={loading || pushing}
                      />
                      <SortHeader
                        field="playlists"
                        label="Playlists"
                        sortBy={sortBy}
                        sortOrder={sortOrder}
                        onSort={handleSort}
                        disabled={loading || pushing}
                      />
                    </div>
                  </div>
                  <ul aria-label="Artists missing from Lidarr">
                    {filteredItems.map((row) => (
                      <PreviewRow
                        key={row.artist_key}
                        row={row}
                        selectedMbid={selected[row.artist_key]}
                        chosenCandidate={chosen[row.artist_key] ?? ""}
                        disabled={interactionDisabled}
                        resolvedCandidates={resolvedCandidates[row.artist_key]}
                        resolveOpen={resolveOpenKey === row.artist_key}
                        resolveMode={resolveMode}
                        resolveMbid={resolveMbid}
                        resolveTerm={resolveTerm}
                        resolveBusy={resolveBusyKey === row.artist_key}
                        resolveError={resolveErrors[row.artist_key] ?? null}
                        onToggle={(checked) => handleToggle(row, checked)}
                        onChooseCandidate={(mbid) => handleChooseCandidate(row, mbid)}
                        onOpenResolve={() => handleOpenResolve(row)}
                        onCloseResolve={() => handleCloseResolve(row.artist_key)}
                        onResolveModeChange={setResolveMode}
                        onResolveMbidChange={setResolveMbid}
                        onResolveTermChange={setResolveTerm}
                        onResolveSubmit={() => void handleResolveSubmit(row)}
                        onPickResolvedCandidate={(candidate) =>
                          handlePickResolvedCandidate(row, candidate)
                        }
                      />
                    ))}
                  </ul>
                </>
              )}

              <div className="flex flex-col gap-3 border-t border-border p-4 sm:flex-row sm:items-center sm:justify-between">
                <p className="text-sm text-fg-muted">
                  {selectedCount === 0
                    ? "Select artists to add to Lidarr."
                    : `${selectedCount} ${selectedCount === 1 ? "artist" : "artists"} selected`}
                </p>
                <div className="flex flex-wrap items-center gap-2">
                  {selectedCount > 0 && (
                    <Button
                      type="button"
                      variant="ghost"
                      onClick={handleClearSelection}
                      disabled={interactionDisabled}
                      className="pointer-coarse:touch-target"
                    >
                      Clear selection
                    </Button>
                  )}
                  <Button
                    type="button"
                    variant="primary"
                    onClick={() => {
                      if (!interactionDisabled) setConfirmOpen(true);
                    }}
                    disabled={selectedCount === 0 || interactionDisabled}
                    className="pointer-coarse:touch-target"
                  >
                    {pushing
                      ? "Adding…"
                      : `Add ${selectedCount} selected ${selectedCount === 1 ? "artist" : "artists"} to Lidarr`}
                  </Button>
                </div>
              </div>
            </Card>
          )}
        </>
      )}

      <ConfirmDialog
        open={confirmOpen && !interactionDisabled}
        onCancel={() => setConfirmOpen(false)}
        onConfirm={() => void handleConfirmAdd()}
        title={`Add ${selectedCount} ${selectedCount === 1 ? "artist" : "artists"} to Lidarr?`}
        message={confirmMessage}
        confirmLabel="Add artists"
        cancelLabel="Cancel"
        variant="primary"
        loading={pushing}
      />
    </div>
  );
}
