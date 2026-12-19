import { Alert, Button, Modal } from "@ui";
import { ExternalLink, Music2 } from "lucide-react";
import { useMemo, useState } from "react";
import { toast } from "sonner";
import type { ExploreItemOut } from "../../api/explore";
import { type CreateScheduledSyncInput, scheduledSyncsAPI } from "../../api/schedules";
import { useSourceCatalog } from "../../contexts/SourceCatalogContext";
import { SOURCE_YOUTUBE_MUSIC } from "../../lib/constants";
import { getSourceLabel } from "../../lib/presentation";
import { isSafeHttpUrl, safeImageUrl } from "../../lib/urls";
import { getErrorMessage } from "../../lib/utils";
import { ScheduleFormModal } from "../playlists/ScheduleFormModal";
import { canCreateSync, cleanSubtitle, itemTypeLabel } from "./itemMeta";

interface SourcePlaylistModalProps {
  item: ExploreItemOut | null;
  isOpen: boolean;
  onClose: () => void;
  onSyncCreated: () => void;
}

export function SourcePlaylistModal({
  item,
  isOpen,
  onClose,
  onSyncCreated,
}: SourcePlaylistModalProps) {
  const sourceCatalog = useSourceCatalog();
  const [showScheduleForm, setShowScheduleForm] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleCreateSync = async (input: CreateScheduledSyncInput) => {
    setSaving(true);
    setError(null);
    try {
      await scheduledSyncsAPI.createScheduledSync(input);
      setShowScheduleForm(false);
      onClose();
      onSyncCreated();
      toast.success(`Sync created for “${input.target_playlist_name}”`);
      return true;
    } catch (e) {
      setError(getErrorMessage(e, "Failed to create sync"));
      return false;
    } finally {
      setSaving(false);
    }
  };

  const thumbnail = safeImageUrl(item?.thumbnail_url);
  const sourceUrl = item && isSafeHttpUrl(item.url) ? item.url : null;
  // Stable identity while the same playlist is open: ScheduleForm keys its
  // apply-once logic on these values, and an inline literal here used to
  // re-trigger it on every parent render, snapping in-progress edits.
  const prefill = useMemo(
    () => ({
      sourceUrl: sourceUrl ?? "",
      playlistName: item?.title ?? "",
      source: item?.source_id || SOURCE_YOUTUBE_MUSIC,
    }),
    [sourceUrl, item?.title, item?.source_id],
  );

  if (!item) return null;
  const sourceLabel = getSourceLabel(item.source_id, sourceCatalog);
  const subtitle = cleanSubtitle(item, sourceCatalog);
  const canSync = canCreateSync(item);

  return (
    <>
      <Modal
        isOpen={isOpen && !showScheduleForm}
        onClose={onClose}
        title={item.title}
        subtitle={subtitle || undefined}
        size="md"
      >
        <div className="flex flex-col gap-5">
          <div className="flex gap-4">
            <div className="relative h-32 w-32 shrink-0 overflow-hidden rounded-lg bg-bg-muted">
              {thumbnail ? (
                <img src={thumbnail} alt="" className="h-full w-full object-cover" />
              ) : (
                <div className="flex h-full w-full items-center justify-center text-fg-subtle">
                  <Music2 size={40} />
                </div>
              )}
            </div>

            <div className="flex min-w-0 flex-col justify-center gap-1">
              <span className="text-caption uppercase tracking-wider text-fg-faint">
                {itemTypeLabel(item.item_type)} · {sourceLabel}
              </span>
            </div>
          </div>

          {error ? <Alert>{error}</Alert> : null}

          <div className="flex flex-wrap gap-2">
            {canSync ? (
              <Button
                onClick={() => {
                  setError(null);
                  setShowScheduleForm(true);
                }}
              >
                Create sync
              </Button>
            ) : null}
            {sourceUrl ? (
              <Button asChild variant={canSync ? "secondary" : "primary"}>
                <a href={sourceUrl} target="_blank" rel="noopener noreferrer">
                  <ExternalLink size={14} />
                  Open in {sourceLabel}
                </a>
              </Button>
            ) : null}
          </div>

          {!canSync ? (
            <p className="text-xs text-fg-muted">
              Syncs are created from playlists. Open this{" "}
              {itemTypeLabel(item.item_type).toLowerCase()} on {sourceLabel} to explore it.
            </p>
          ) : null}
        </div>
      </Modal>

      {canSync ? (
        <ScheduleFormModal
          isOpen={showScheduleForm}
          onClose={() => setShowScheduleForm(false)}
          onSubmit={handleCreateSync}
          prefill={prefill}
          isLoading={saving}
          error={error}
        />
      ) : null}
    </>
  );
}
