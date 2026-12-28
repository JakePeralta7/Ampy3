/**
 * Lidarr preview and approval UI: unmatched local artists classified against
 * Lidarr with explicit candidate choices for ambiguous names, disabled
 * unsafe rows, a final confirmation dialog and a capped idempotent add run.
 */
import { Alert, Badge, Button, ConfirmDialog, Select, Skeleton } from "@ui";
import { RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import type {
  IntegrationConnection,
  IntegrationPreviewArtist,
  IntegrationPreviewResponse,
} from "../../../api/integrations";
import {
  useIntegrationConnectionMutations,
  useLidarrPreview,
} from "../../../hooks/useIntegrations";
import { getErrorMessage } from "../../../lib/utils";
import type { ConnectionDraftState } from "../useConnectionDraft";

interface LidarrPreviewSectionProps {
  integrationId: string;
  connection: IntegrationConnection;
  draftState: ConnectionDraftState;
  canOperate: boolean;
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

function shortMbid(mbid: string): string {
  return mbid.length > 8 ? `${mbid.slice(0, 8)}…` : mbid;
}

function savedConfigString(connection: IntegrationConnection, key: string): string {
  const value = connection.config?.[key];
  if (value === null || value === undefined) return "";
  return String(value);
}

function PreviewRow({
  row,
  selectedMbid,
  chosenCandidate,
  disabled,
  onToggle,
  onChooseCandidate,
}: {
  row: IntegrationPreviewArtist;
  selectedMbid: string | undefined;
  chosenCandidate: string;
  disabled: boolean;
  onToggle: (checked: boolean) => void;
  onChooseCandidate: (foreignArtistId: string) => void;
}) {
  const badge = STATE_BADGES[row.match_state] ?? {
    label: row.match_state,
    variant: "neutral" as const,
  };
  const candidates = row.candidates ?? [];
  const isAmbiguous = row.match_state === "ambiguous";
  const exactCandidate = candidates[0];
  const selectedCandidate = isAmbiguous
    ? candidates.find((candidate) => candidate.foreign_artist_id === chosenCandidate)
    : exactCandidate;
  const selectable =
    row.match_state === "ready" ||
    (isAmbiguous && chosenCandidate !== "" && selectedCandidate !== undefined);
  const checked = selectable && selectedMbid === selectedCandidate?.foreign_artist_id;
  const checkboxId = `lidarr-select-${row.artist_key.replace(/[^a-zA-Z0-9_-]/g, "-")}`;

  return (
    <tr className="border-t border-border align-top">
      <td className="py-2 pe-2">
        <label
          htmlFor={checkboxId}
          className="flex min-h-11 min-w-11 cursor-pointer items-center justify-center"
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
      </td>
      <th scope="row" className="py-2 pe-3 text-left font-medium text-fg">
        {row.artist_display}
      </th>
      <td className="py-2 pe-3 text-fg-muted">{row.track_count}</td>
      <td className="py-2 pe-3">
        <div className="space-y-1">
          <Badge variant={badge.variant}>{badge.label}</Badge>
          {row.message && <p className="text-caption text-fg-faint">{row.message}</p>}
        </div>
      </td>
      <td className="py-2">
        {isAmbiguous ? (
          <div className="space-y-1">
            <Select
              aria-label={`Lidarr match for ${row.artist_display}`}
              value={chosenCandidate}
              onChange={(event) => onChooseCandidate(event.target.value)}
              disabled={disabled}
            >
              <option value="">Choose match</option>
              {candidates.map((candidate) => (
                <option key={candidate.foreign_artist_id} value={candidate.foreign_artist_id}>
                  {candidate.disambiguation
                    ? `${candidate.artist_name} (${candidate.disambiguation})`
                    : candidate.artist_name}
                </option>
              ))}
            </Select>
          </div>
        ) : selectedCandidate ? (
          <span className="text-fg">
            {selectedCandidate.artist_name}{" "}
            <span className="text-caption text-fg-faint">
              (MBID {shortMbid(selectedCandidate.foreign_artist_id)})
            </span>
          </span>
        ) : (
          <span className="text-fg-faint">—</span>
        )}
      </td>
    </tr>
  );
}

export function LidarrPreviewSection({
  integrationId,
  connection,
  draftState,
  canOperate,
}: LidarrPreviewSectionProps) {
  const previewMutation = useLidarrPreview(integrationId);
  const { push } = useIntegrationConnectionMutations(integrationId);
  const [result, setResult] = useState<IntegrationPreviewResponse | null>(null);
  const [selected, setSelected] = useState<Record<string, string>>({});
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(false);
  const [pushing, setPushing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const generation = useRef(0);
  const savedBaseUrl = savedConfigString(connection, "base_url");
  const connectionKey = `${connection.revision}|${connection.state}|${connection.enabled}|${savedBaseUrl}`;
  const lastConnectionKey = useRef(connectionKey);

  const previewDisabled =
    !connection.configured ||
    !connection.enabled ||
    !canOperate ||
    draftState.dirty ||
    loading ||
    pushing;
  const interactionDisabled =
    !connection.configured ||
    !connection.enabled ||
    !canOperate ||
    draftState.dirty ||
    loading ||
    pushing;
  const selectedCount = Object.keys(selected).length;

  // Any saved connection change (save/reload/disconnect/base-URL change) makes
  // the prior preview selection stale; drop it immediately and ignore an
  // in-flight preview response from the previous connection.
  useEffect(() => {
    if (lastConnectionKey.current === connectionKey) return;
    lastConnectionKey.current = connectionKey;
    generation.current += 1;
    setResult(null);
    setSelected({});
    setChosen({});
    setError(null);
    setConfirmOpen(false);
    setLoading(false);
  }, [connectionKey]);

  useEffect(() => {
    if (interactionDisabled) setConfirmOpen(false);
  }, [interactionDisabled]);

  const handlePreview = async () => {
    const requestGeneration = generation.current;
    setError(null);
    setResult(null);
    setSelected({});
    setChosen({});
    setLoading(true);
    try {
      const preview = await previewMutation.mutateAsync(connection.target_id);
      if (requestGeneration !== generation.current) return;
      setResult(preview);
    } catch (err) {
      if (requestGeneration !== generation.current) return;
      setError(getErrorMessage(err, "Failed to preview unmatched artists in Lidarr"));
    } finally {
      if (requestGeneration === generation.current) setLoading(false);
    }
  };

  const handleToggle = (row: IntegrationPreviewArtist, checked: boolean) => {
    if (interactionDisabled) return;
    const mbid =
      row.match_state === "ambiguous"
        ? chosen[row.artist_key]
        : (row.candidates ?? [])[0]?.foreign_artist_id;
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

  const handleCancel = () => {
    setResult(null);
    setSelected({});
    setChosen({});
    setError(null);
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

  return (
    <section
      aria-labelledby="lidarr-preview-heading"
      className="space-y-4 border-t border-border pt-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h4 id="lidarr-preview-heading" className="text-sm font-medium text-fg">
            Artists missing from Lidarr
          </h4>
          <p className="mt-1 text-xs text-fg-muted">
            Preview unmatched artists, choose exact matches, and approve the artists to add.
          </p>
        </div>
        <Button
          type="button"
          variant="secondary"
          icon={<RefreshCw size={14} />}
          onClick={() => void handlePreview()}
          disabled={previewDisabled}
          title={
            previewDisabled && !loading && !pushing
              ? "Save and enable the connection before previewing"
              : loading
                ? "Loading unmatched artists from Lidarr"
                : pushing
                  ? "Adding selected artists to Lidarr"
                  : "Preview unmatched artists in Lidarr"
          }
        >
          {loading ? "Loading…" : result ? "Refresh" : "Preview unmatched artists"}
        </Button>
      </div>

      {error && (
        <Alert variant="error" role="alert" className="flex gap-2">
          <p className="text-sm">{error}</p>
        </Alert>
      )}

      {loading && (
        <div className="space-y-2" role="status" aria-label="Finding unmatched artists in Lidarr">
          <Skeleton className="h-8" />
          <Skeleton className="h-8" />
          <Skeleton className="h-8" />
        </div>
      )}

      {!loading && result && (
        <div className="space-y-3">
          <p className="text-sm text-fg-muted" role="status">
            {result.unmatched_count} unmatched {result.unmatched_count === 1 ? "artist" : "artists"}{" "}
            · {result.already_in_lidarr_count} already in Lidarr
          </p>
          {result.truncated && (
            <Alert variant="warning" role="status">
              <p className="text-sm">Showing the first 20 unmatched artists.</p>
            </Alert>
          )}
          {(result.items ?? []).length === 0 ? (
            <Alert variant="info" role="status">
              <p className="text-sm">
                No unmatched artists found. Run a sync or review unmatched tracks first.
              </p>
            </Alert>
          ) : (
            <>
              <section
                aria-label="Unmatched artists"
                className="overflow-x-auto rounded-md border border-border"
              >
                <table className="w-full text-sm">
                  <caption className="sr-only">Artists missing from Lidarr</caption>
                  <thead>
                    <tr className="bg-bg-muted text-left text-xs text-fg-muted">
                      <th scope="col" className="px-2 py-2">
                        <span className="sr-only">Select</span>
                      </th>
                      <th scope="col" className="px-2 py-2">
                        Artist
                      </th>
                      <th scope="col" className="px-2 py-2">
                        Tracks
                      </th>
                      <th scope="col" className="px-2 py-2">
                        Match
                      </th>
                      <th scope="col" className="px-2 py-2">
                        Lidarr match
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {(result.items ?? []).map((row) => (
                      <PreviewRow
                        key={row.artist_key}
                        row={row}
                        selectedMbid={selected[row.artist_key]}
                        chosenCandidate={chosen[row.artist_key] ?? ""}
                        disabled={interactionDisabled}
                        onToggle={(checked) => handleToggle(row, checked)}
                        onChooseCandidate={(mbid) => handleChooseCandidate(row, mbid)}
                      />
                    ))}
                  </tbody>
                </table>
              </section>
              <div className="flex flex-wrap items-center gap-3">
                <Button
                  type="button"
                  variant="primary"
                  onClick={() => {
                    if (!interactionDisabled) setConfirmOpen(true);
                  }}
                  disabled={selectedCount === 0 || interactionDisabled}
                >
                  {pushing
                    ? "Adding…"
                    : `Add ${selectedCount} selected ${selectedCount === 1 ? "artist" : "artists"} to Lidarr`}
                </Button>
                <Button type="button" variant="secondary" onClick={handleCancel} disabled={pushing}>
                  Cancel
                </Button>
              </div>
            </>
          )}
        </div>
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
    </section>
  );
}
