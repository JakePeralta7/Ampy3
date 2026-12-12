import { Alert, Button, Field, Input, Select } from "@ui";
import type React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { CreateScheduledSyncInput, ScheduledSync } from "../../api/schedules";
import { TargetSelectDropdown } from "../../components/ui/TargetSelectDropdown";
import { SOURCE_DEEZER, SOURCE_YOUTUBE_MUSIC, TARGET_PLEX } from "../../lib/constants";

export interface ScheduleFormPrefill {
  sourceUrl: string;
  playlistName: string;
  source?: string;
}

interface ScheduleFormProps {
  /**
   * Boolean contract: resolve true only when the save succeeded. The form
   * resets exclusively on true, so a failed save (false or a rejection)
   * preserves everything the user typed.
   */
  onSubmit: (input: CreateScheduledSyncInput) => Promise<boolean>;
  editingSync?: ScheduledSync | null;
  prefill?: ScheduleFormPrefill;
  onCancel?: () => void;
  isLoading?: boolean;
  error?: string | null;
}

const SCHEDULE_INTERVALS = [
  { value: "every_6h", label: "Every 6 hours" },
  { value: "every_12h", label: "Every 12 hours" },
  { value: "every_24h", label: "Every 24 hours" },
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
];

const SOURCES = [
  { value: SOURCE_YOUTUBE_MUSIC, label: "YouTube Music" },
  { value: SOURCE_DEEZER, label: "Deezer" },
];

export function ScheduleForm({
  onSubmit,
  editingSync,
  prefill,
  onCancel,
  isLoading = false,
  error,
}: ScheduleFormProps) {
  const [source, setSource] = useState(SOURCE_YOUTUBE_MUSIC);
  const [targetIds, setTargetIds] = useState<string[]>([TARGET_PLEX]);
  const [sourceUrl, setSourceUrl] = useState("");
  const [targetPlaylistName, setTargetPlaylistName] = useState("");
  const [scheduleInterval, setScheduleInterval] = useState("daily");
  const [formError, setFormError] = useState<string | null>(null);

  const resetForm = useCallback(() => {
    setSource(SOURCE_YOUTUBE_MUSIC);
    setTargetIds([TARGET_PLEX]);
    setSourceUrl("");
    setTargetPlaylistName("");
    setScheduleInterval("daily");
    setFormError(null);
  }, []);

  // Apply editing/prefill state keyed by *values*, not object identity: the
  // Explore modal builds a fresh prefill object on every render, and the
  // syncs list hands us a fresh editingSync on every poll. Keying on the
  // editing id / prefill fields means those new identities cannot snap-reset
  // a form the user is mid-edit on; a genuinely new editing target or
  // prefill (different key) still applies.
  const appliedSourceKeyRef = useRef<string | null>(null);
  const sourceKey = editingSync
    ? `edit:${editingSync.id}`
    : prefill
      ? `prefill:${prefill.source ?? ""}|${prefill.sourceUrl}|${prefill.playlistName}`
      : "empty";

  useEffect(() => {
    if (appliedSourceKeyRef.current === sourceKey) return;
    appliedSourceKeyRef.current = sourceKey;
    if (editingSync) {
      setSource(editingSync.source);
      setTargetIds(editingSync.target_ids || [TARGET_PLEX]);
      setSourceUrl(editingSync.source_url);
      setTargetPlaylistName(editingSync.target_playlist_name);
      setScheduleInterval(editingSync.schedule_interval);
    } else if (prefill) {
      setSource(prefill.source ?? SOURCE_YOUTUBE_MUSIC);
      setTargetIds([TARGET_PLEX]);
      setSourceUrl(prefill.sourceUrl);
      setTargetPlaylistName(prefill.playlistName);
      setScheduleInterval("daily");
      setFormError(null);
    } else {
      resetForm();
    }
    // editingSync/prefill are read only when sourceKey changes (keyed above);
    // they stay in the deps so the early return above is the only guard.
  }, [sourceKey, editingSync, prefill, resetForm]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setFormError(null);

    if (!sourceUrl.trim()) {
      setFormError("Playlist URL is required");
      return;
    }
    if (!targetPlaylistName.trim()) {
      setFormError("Playlist name is required");
      return;
    }
    if (targetIds.length === 0) {
      setFormError("At least one target is required");
      return;
    }

    try {
      const input: CreateScheduledSyncInput = {
        source,
        target_ids: targetIds,
        source_url: sourceUrl.trim(),
        target_playlist_name: targetPlaylistName.trim(),
        schedule_interval: scheduleInterval,
      };

      const success = await onSubmit(input);
      // Reset only on reported success: a false return (parent showed the
      // error inline) or a rejection keeps the user's input intact.
      if (success) resetForm();
    } catch {
      // Error handled by parent component; preserve the entered values.
    }
  };

  return (
    <form
      onSubmit={handleSubmit}
      onKeyDown={(e) => {
        if (e.key === "Escape") onCancel?.();
      }}
    >
      <div className="space-y-4">
        {(formError || error) && <Alert>{formError || error}</Alert>}

        <Field id="schedule-source" label="Source *">
          <Select value={source} onChange={(e) => setSource(e.target.value)} disabled={isLoading}>
            {SOURCES.map((s) => (
              <option key={s.value} value={s.value}>
                {s.label}
              </option>
            ))}
          </Select>
        </Field>

        <div>
          <p className="mb-2 text-sm font-medium text-fg-muted">Targets * (select multiple)</p>
          <TargetSelectDropdown value={targetIds} onChange={setTargetIds} disabled={isLoading} />
        </div>

        <Field id="schedule-source-url" label="Playlist URL *">
          <Input
            id="schedule-source-url"
            type="url"
            value={sourceUrl}
            onChange={(e) => setSourceUrl(e.target.value)}
            placeholder="https://music.youtube.com/playlist?list=..."
            disabled={isLoading}
          />
        </Field>

        <Field id="schedule-name" label="Playlist Name *">
          <Input
            id="schedule-name"
            type="text"
            value={targetPlaylistName}
            onChange={(e) => setTargetPlaylistName(e.target.value)}
            placeholder="e.g., Synced Playlist"
            disabled={isLoading}
          />
        </Field>

        <Field id="schedule-interval" label="Sync Frequency *">
          <Select
            value={scheduleInterval}
            onChange={(e) => setScheduleInterval(e.target.value)}
            disabled={isLoading}
          >
            {SCHEDULE_INTERVALS.map((s) => (
              <option key={s.value} value={s.value}>
                {s.label}
              </option>
            ))}
          </Select>
        </Field>

        <div className="flex gap-2 pt-4">
          <Button type="submit" variant="primary" loading={isLoading}>
            {isLoading ? "Saving..." : editingSync ? "Update" : "Add"}
          </Button>
          <Button
            type="button"
            variant="secondary"
            disabled={isLoading}
            onClick={() => {
              resetForm();
              onCancel?.();
            }}
          >
            Cancel
          </Button>
        </div>
      </div>
    </form>
  );
}
