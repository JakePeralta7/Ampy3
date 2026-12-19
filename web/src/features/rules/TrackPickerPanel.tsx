import { Button } from "@ui";
import { AlertCircle, RefreshCw, Search, X } from "lucide-react";
import type { UnmatchedTrack } from "../../api/syncs";

interface TrackPickerPanelProps {
  tracks: UnmatchedTrack[];
  filteredTracks: UnmatchedTrack[];
  loading: boolean;
  error: string | null;
  search: string;
  onSearchChange: (value: string) => void;
  onRefresh: () => void;
  onClose: () => void;
  onSelect: (track: UnmatchedTrack) => void;
}

/** Filterable list of unmatched tracks used to fill the test inputs. */
export function TrackPickerPanel({
  tracks,
  filteredTracks,
  loading,
  error,
  search,
  onSearchChange,
  onRefresh,
  onClose,
  onSelect,
}: TrackPickerPanelProps) {
  return (
    <div className="mt-2 border border-border rounded-lg bg-bg-surface overflow-hidden">
      <div className="flex items-center justify-between px-3 py-2 border-b border-border bg-bg-muted">
        <span className="text-xs font-medium text-fg-muted">Unmatched Tracks</span>
        <div className="flex items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="xs"
            icon={<RefreshCw size={14} />}
            aria-label="Refresh unmatched tracks"
            onClick={onRefresh}
            disabled={loading}
          />
          <Button
            type="button"
            variant="ghost"
            size="xs"
            icon={<X size={14} />}
            aria-label="Close picker"
            onClick={onClose}
          />
        </div>
      </div>
      {error && (
        <div className="flex items-center gap-2 px-3 py-2 border-b border-border bg-danger-500/10">
          <AlertCircle size={12} className="shrink-0 text-danger-500" />
          <span className="flex-1 text-xs text-danger-500">{error}</span>
          <Button variant="secondary" size="xs" onClick={onRefresh}>
            Retry
          </Button>
        </div>
      )}
      <div className="px-3 py-2 border-b border-border">
        <div className="relative">
          <Search size={12} className="absolute left-2 top-1/2 -translate-y-1/2 text-fg-subtle" />
          <input
            type="text"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Filter tracks..."
            className="w-full pl-7 pr-2 py-1.5 text-xs bg-bg-surface border border-border rounded-sm focus-ring placeholder-fg-subtle"
          />
        </div>
      </div>
      <div className="max-h-60 overflow-y-auto">
        {loading ? (
          <div className="px-3 py-4 text-center text-xs text-fg-muted">
            Loading unmatched tracks...
          </div>
        ) : filteredTracks.length === 0 ? (
          <div className="px-3 py-4 text-center text-xs text-fg-muted">
            {tracks.length === 0 ? "No unmatched tracks found" : "No tracks match your filter"}
          </div>
        ) : (
          filteredTracks.map((track) => (
            <button
              type="button"
              // sync_id alone is not unique: several unmatched tracks can
              // come from the same sync, and duplicate keys make React
              // drop rows and select the wrong one.
              key={`${track.sync_id}-${track.source_title}-${track.source_artist}`}
              onClick={() => onSelect(track)}
              className="w-full px-3 py-2 text-left hover:bg-bg-muted transition-colors duration-fast border-b border-border last:border-0 focus-ring"
            >
              <div className="text-xs font-medium text-fg truncate">
                {track.source_title || "Unknown"}
              </div>
              <div className="text-xs text-fg-muted truncate">
                {track.source_artist || "Unknown"}
                {track.source_album ? ` — ${track.source_album}` : ""}
              </div>
              <div className="text-xs text-fg-subtle mt-0.5 truncate">{track.sync_name}</div>
            </button>
          ))
        )}
      </div>
    </div>
  );
}
