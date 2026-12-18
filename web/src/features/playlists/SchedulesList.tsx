import { Badge, Button, Card, type Column, ConfirmDialog, CopyButton, DataTable } from "@ui";
import { Pause, Pencil, Play, RotateCw, Trash2 } from "lucide-react";
import { useCallback, useMemo, useState } from "react";
import type { ScheduledSync } from "../../api/schedules";
import { ErrorBanner } from "../../components/ui/ErrorBanner";
import { getSourceLabel } from "../../lib/constants";
import { formatTimestamp } from "../../lib/utils";

interface SchedulesListProps {
  syncs: ScheduledSync[];
  loading: boolean;
  error?: string | null;
  onEdit: (sync: ScheduledSync) => void;
  onDelete: (sync: ScheduledSync) => void;
  onToggleActive: (sync: ScheduledSync) => void;
  onSyncNow: (sync: ScheduledSync) => void;
  onViewDetails: (sync: ScheduledSync) => void;
  onBulkSyncNow: (ids: number[]) => Promise<void>;
  onBulkToggleActive: (ids: number[], isActive: boolean) => Promise<void>;
  onBulkDelete: (ids: number[]) => Promise<void>;
  onRetry?: () => void;
  refreshing?: boolean;
}

const INTERVAL_LABELS: Record<string, string> = {
  every_6h: "Every 6h",
  every_12h: "Every 12h",
  every_24h: "Every 24h",
  daily: "Daily",
  weekly: "Weekly",
};

function intervalLabel(interval: string): string {
  // Prototype-safe: server-supplied values like "toString" must render raw.
  return Object.hasOwn(INTERVAL_LABELS, interval) ? INTERVAL_LABELS[interval] : interval;
}

/** Backend sets `status: "running"` while an in-flight SyncRun exists. */
function isSyncRunning(sync: ScheduledSync): boolean {
  return sync.status === "running";
}

interface ScheduleActionsProps {
  sync: ScheduledSync;
  onSyncNow: (sync: ScheduledSync) => void;
  onToggleActive: (sync: ScheduledSync) => void;
  onEdit: (sync: ScheduledSync) => void;
  onDelete: (sync: ScheduledSync) => void;
}

/**
 * Row actions shared by the table cell and the narrow card (pin
 * renderCard): one renderer so both presentations keep identical
 * handlers, aria-labels and titles. The coarse-pointer touch target
 * (ui-components --size-control-touch, 2.75rem = 44px) only grows the
 * targets on touch devices; the dense desktop row is unchanged.
 */
function ScheduleActions({
  sync,
  onSyncNow,
  onToggleActive,
  onEdit,
  onDelete,
}: ScheduleActionsProps) {
  return (
    <div className="flex items-center gap-1">
      <Button
        variant="ghost"
        size="xs"
        icon={
          <RotateCw
            size={14}
            className={isSyncRunning(sync) ? "motion-safe:animate-spin" : undefined}
          />
        }
        onClick={(e) => {
          e.stopPropagation();
          onSyncNow(sync);
        }}
        aria-label={`Sync now: ${sync.target_playlist_name}`}
        title="Sync now"
        className="pointer-coarse:touch-target"
      />
      <Button
        variant="ghost"
        size="xs"
        icon={sync.is_active ? <Pause size={14} /> : <Play size={14} />}
        onClick={(e) => {
          e.stopPropagation();
          onToggleActive(sync);
        }}
        aria-label={`${sync.is_active ? "Pause" : "Resume"}: ${sync.target_playlist_name}`}
        title={sync.is_active ? "Pause" : "Resume"}
        className="pointer-coarse:touch-target"
      />
      <Button
        variant="ghost"
        size="xs"
        icon={<Pencil size={14} />}
        onClick={(e) => {
          e.stopPropagation();
          onEdit(sync);
        }}
        aria-label={`Edit: ${sync.target_playlist_name}`}
        title="Edit"
        className="pointer-coarse:touch-target"
      />
      <Button
        variant="ghost"
        size="xs"
        icon={<Trash2 size={14} />}
        onClick={(e) => {
          e.stopPropagation();
          onDelete(sync);
        }}
        aria-label={`Delete: ${sync.target_playlist_name}`}
        title="Delete"
        className="pointer-coarse:touch-target text-danger-500 hover:bg-danger-500/10"
      />
    </div>
  );
}

export function SchedulesList({
  syncs,
  loading,
  error,
  onEdit,
  onDelete,
  onToggleActive,
  onSyncNow,
  onViewDetails,
  onBulkSyncNow,
  onBulkToggleActive,
  onBulkDelete,
  onRetry,
  refreshing = false,
}: SchedulesListProps) {
  const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set());
  const [bulkDeleteConfirm, setBulkDeleteConfirm] = useState(false);

  const toggleOne = useCallback((id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }, []);

  const selectedSyncs = useMemo(
    () => syncs.filter((s) => selectedIds.has(s.id)),
    [syncs, selectedIds],
  );
  const anyActive = selectedSyncs.some((s) => s.is_active);
  const anyPaused = selectedSyncs.some((s) => !s.is_active);

  const handleBulkSyncNow = async () => {
    const ids = Array.from(selectedIds);
    setSelectedIds(new Set());
    await onBulkSyncNow(ids);
  };

  // Explicit intent per button: a mixed selection shows both Pause and
  // Resume, and each must request its own target state — deriving it from
  // `anyActive` here made "Resume" pause everything when any sync was active.
  const handleBulkToggleActive = async (isActive: boolean) => {
    const ids = Array.from(selectedIds);
    setSelectedIds(new Set());
    await onBulkToggleActive(ids, isActive);
  };

  const handleBulkDelete = async () => {
    const ids = Array.from(selectedIds);
    setSelectedIds(new Set());
    setBulkDeleteConfirm(false);
    await onBulkDelete(ids);
  };

  const columns: Column<ScheduledSync>[] = useMemo(
    () => [
      {
        id: "select",
        header: "",
        className: "w-10",
        headerClassName: "w-10",
        cell: (sync: ScheduledSync) => (
          <input
            type="checkbox"
            aria-label={`Select ${sync.target_playlist_name}`}
            checked={selectedIds.has(sync.id)}
            onChange={() => toggleOne(sync.id)}
            onClick={(e) => e.stopPropagation()}
            className="h-4 w-4 rounded border-border text-accent-500 focus:ring-accent-500 bg-bg-surface cursor-pointer"
          />
        ),
      },
      {
        id: "title",
        header: "Title",
        sortable: true,
        filterable: true,
        sortValue: (sync: ScheduledSync) => sync.target_playlist_name,
        filterValue: (sync: ScheduledSync) => sync.target_playlist_name,
        cell: (sync: ScheduledSync) => (
          <div className="text-fg">
            <div className="font-medium hover:text-accent-500 flex items-center gap-1.5 group">
              {sync.target_playlist_name}
              <CopyButton value={sync.target_playlist_name} label="playlist name" />
            </div>
          </div>
        ),
      },
      {
        id: "source",
        header: "Source",
        sortable: true,
        filterable: true,
        cell: (sync: ScheduledSync) => (
          <span className="text-fg-muted inline-flex items-center gap-1.5 group">
            <span>{getSourceLabel(sync.source)}</span>
            <CopyButton value={sync.source} label="source" />
          </span>
        ),
      },
      {
        id: "target",
        header: "Target",
        sortable: true,
        filterable: true,
        sortValue: (sync: ScheduledSync) => sync.target_ids.join(", "),
        cell: (sync: ScheduledSync) => (
          <span className="text-fg-muted inline-flex items-center gap-1.5 group">
            <span className="inline-flex gap-1">
              {sync.target_ids.map((tid) => (
                <Badge key={tid} variant="neutral">
                  {tid}
                </Badge>
              ))}
            </span>
            <CopyButton value={sync.target_ids.join(", ")} label="targets" />
          </span>
        ),
      },
      {
        id: "schedule",
        header: "Schedule",
        sortable: true,
        filterable: true,
        sortValue: (sync: ScheduledSync) => intervalLabel(sync.schedule_interval),
        cell: (sync: ScheduledSync) => (
          <span className="text-fg-muted">{intervalLabel(sync.schedule_interval)}</span>
        ),
      },
      {
        id: "last_sync",
        header: "Last Sync",
        sortable: true,
        sortValue: (sync: ScheduledSync) => sync.last_synced_at || "",
        cell: (sync: ScheduledSync) => (
          <span className="text-fg-muted">
            {formatTimestamp(sync.last_synced_at ?? "") || "Never"}
          </span>
        ),
      },
      {
        id: "next_sync",
        header: "Next Sync",
        sortable: true,
        sortValue: (sync: ScheduledSync) => sync.next_sync_at || "",
        cell: (sync: ScheduledSync) => (
          <span className="text-fg-muted">
            {formatTimestamp(sync.next_sync_at ?? "") || "Never"}
          </span>
        ),
      },
      {
        id: "status",
        header: "Status",
        sortable: true,
        filterable: true,
        sortValue: (sync: ScheduledSync) => (sync.is_active ? "Active" : "Paused"),
        cell: (sync: ScheduledSync) => (
          <div className="flex items-center gap-2">
            <Badge variant={sync.is_active ? "success" : "neutral"}>
              {sync.is_active ? "Active" : "Paused"}
            </Badge>
            {sync.error_message && (
              <span className="text-danger-500 cursor-help" title={sync.error_message}>
                ⚠️
              </span>
            )}
          </div>
        ),
      },
      {
        id: "actions",
        header: "Actions",
        cell: (sync: ScheduledSync) => (
          <ScheduleActions
            sync={sync}
            onSyncNow={onSyncNow}
            onToggleActive={onToggleActive}
            onEdit={onEdit}
            onDelete={onDelete}
          />
        ),
      },
    ],
    [onEdit, onDelete, onToggleActive, onSyncNow, selectedIds, toggleOne],
  );

  if (error && syncs.length === 0) {
    return (
      <Card padding="md">
        <ErrorBanner error={error} onRetry={onRetry} />
      </Card>
    );
  }

  return (
    <div className="relative">
      {error && (
        <div className="mb-4">
          <ErrorBanner error={error} onRetry={onRetry} />
        </div>
      )}
      <Card padding="none">
        {refreshing && <div className="h-1 bg-accent-500/50 animate-pulse rounded-t" />}

        {selectedIds.size > 0 && (
          <div className="flex flex-wrap items-center gap-3 px-4 py-2.5 bg-accent-500/10 border-b border-accent-500/20">
            <span className="text-sm font-medium text-accent-500">{selectedIds.size} selected</span>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                variant="ghost"
                size="xs"
                icon={<RotateCw size={14} />}
                onClick={handleBulkSyncNow}
                className="pointer-coarse:touch-target"
              >
                Sync Now
              </Button>
              {anyActive && (
                <Button
                  variant="ghost"
                  size="xs"
                  icon={<Pause size={14} />}
                  onClick={() => handleBulkToggleActive(false)}
                  className="pointer-coarse:touch-target"
                >
                  Pause
                </Button>
              )}
              {anyPaused && (
                <Button
                  variant="ghost"
                  size="xs"
                  icon={<Play size={14} />}
                  onClick={() => handleBulkToggleActive(true)}
                  className="pointer-coarse:touch-target"
                >
                  Resume
                </Button>
              )}
              <Button
                variant="ghost"
                size="xs"
                icon={<Trash2 size={14} />}
                onClick={() => setBulkDeleteConfirm(true)}
                className="pointer-coarse:touch-target text-danger-500 hover:bg-danger-500/10"
              >
                Delete
              </Button>
            </div>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => setSelectedIds(new Set())}
              className="pointer-coarse:touch-target ml-auto"
            >
              Clear selection
            </Button>
          </div>
        )}

        <div className="p-4 pb-0">
          <DataTable
            columns={columns}
            data={syncs}
            keyExtractor={(sync) => sync.id}
            onRowClick={onViewDetails}
            loading={loading}
            renderCard={(sync) => (
              <div className="flex gap-2 px-4 py-3">
                <label className="pointer-coarse:touch-target flex shrink-0 cursor-pointer items-center justify-center">
                  <span className="sr-only">Select {sync.target_playlist_name}</span>
                  <input
                    type="checkbox"
                    checked={selectedIds.has(sync.id)}
                    onChange={() => toggleOne(sync.id)}
                    onClick={(e) => e.stopPropagation()}
                    className="h-4 w-4 rounded border-border text-accent-500 focus:ring-accent-500 bg-bg-surface cursor-pointer"
                  />
                </label>
                <div className="min-w-0 flex-1 space-y-2">
                  <div className="flex items-start gap-1.5">
                    <button
                      type="button"
                      onClick={() => onViewDetails(sync)}
                      className="pointer-coarse:touch-target min-w-0 flex-1 text-start font-medium break-words text-fg hover:text-accent-500"
                    >
                      {sync.target_playlist_name}
                    </button>
                    <CopyButton
                      value={sync.target_playlist_name}
                      label="playlist name"
                      className="mt-3"
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant={sync.is_active ? "success" : "neutral"}>
                      {sync.is_active ? "Active" : "Paused"}
                    </Badge>
                    {sync.error_message && (
                      <span className="text-danger-500 cursor-help" title={sync.error_message}>
                        ⚠️
                      </span>
                    )}
                  </div>
                  {/* Labels use fg-muted, not the decorative-only fg-subtle token, so they meet contrast. */}
                  <dl className="space-y-1 text-sm">
                    <div className="flex gap-2">
                      <dt className="w-20 shrink-0 text-fg-muted">Source</dt>
                      <dd className="text-fg-muted flex min-w-0 items-center gap-1.5">
                        <span className="break-words">{getSourceLabel(sync.source)}</span>
                        <CopyButton value={sync.source} label="source" />
                      </dd>
                    </div>
                    <div className="flex gap-2">
                      <dt className="w-20 shrink-0 text-fg-muted">Target</dt>
                      <dd className="text-fg-muted flex min-w-0 items-center gap-1.5">
                        <span className="flex flex-wrap gap-1">
                          {sync.target_ids.map((tid) => (
                            <Badge key={tid} variant="neutral">
                              {tid}
                            </Badge>
                          ))}
                        </span>
                        <CopyButton value={sync.target_ids.join(", ")} label="targets" />
                      </dd>
                    </div>
                    <div className="flex gap-2">
                      <dt className="w-20 shrink-0 text-fg-muted">Schedule</dt>
                      <dd className="text-fg-muted">{intervalLabel(sync.schedule_interval)}</dd>
                    </div>
                    <div className="flex gap-2">
                      <dt className="w-20 shrink-0 text-fg-muted">Last sync</dt>
                      <dd className="text-fg-muted">
                        {formatTimestamp(sync.last_synced_at ?? "") || "Never"}
                      </dd>
                    </div>
                    <div className="flex gap-2">
                      <dt className="w-20 shrink-0 text-fg-muted">Next sync</dt>
                      <dd className="text-fg-muted">
                        {formatTimestamp(sync.next_sync_at ?? "") || "Never"}
                      </dd>
                    </div>
                  </dl>
                  <ScheduleActions
                    sync={sync}
                    onSyncNow={onSyncNow}
                    onToggleActive={onToggleActive}
                    onEdit={onEdit}
                    onDelete={onDelete}
                  />
                </div>
              </div>
            )}
          />
        </div>
      </Card>

      <ConfirmDialog
        open={bulkDeleteConfirm}
        onCancel={() => setBulkDeleteConfirm(false)}
        onConfirm={handleBulkDelete}
        title="Delete Schedules"
        message={`Are you sure you want to delete ${selectedIds.size} schedule(s)? This will also delete their playlist tracks and history.`}
        confirmLabel="Delete All"
        variant="danger"
      />
    </div>
  );
}
