/**
 * Unmatched-track picker state for the rule TestPanel. Tracks are refetched on
 * every open/refresh because they change as syncs run.
 */

import { useCallback, useState } from "react";
import { syncsAPI, type UnmatchedTrack } from "../../api/syncs";
import { getErrorMessage } from "../../lib/utils";

interface UseTrackPickerArgs {
  onSelect: (track: UnmatchedTrack) => void;
}

export function useTrackPicker({ onSelect }: UseTrackPickerArgs) {
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerTracks, setPickerTracks] = useState<UnmatchedTrack[]>([]);
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerSearch, setPickerSearch] = useState("");
  const [pickerError, setPickerError] = useState<string | null>(null);

  const fetchPickerTracks = useCallback(async () => {
    setPickerLoading(true);
    setPickerError(null);
    try {
      const tracks = await syncsAPI.getUnmatchedTracks(100);
      setPickerTracks(tracks);
    } catch (e) {
      setPickerError(getErrorMessage(e, "Failed to load unmatched tracks"));
      setPickerTracks([]);
    } finally {
      setPickerLoading(false);
    }
  }, []);

  const openPicker = useCallback(async () => {
    setPickerOpen(true);
    setPickerSearch("");
    await fetchPickerTracks();
  }, [fetchPickerTracks]);

  const closePicker = useCallback(() => {
    setPickerOpen(false);
  }, []);

  const selectFromPicker = useCallback(
    (track: UnmatchedTrack) => {
      onSelect(track);
      setPickerOpen(false);
      setPickerSearch("");
    },
    [onSelect],
  );

  const filteredPickerTracks = pickerSearch
    ? pickerTracks.filter(
        (t) =>
          (t.source_title?.toLowerCase().includes(pickerSearch.toLowerCase()) ?? false) ||
          (t.source_artist?.toLowerCase().includes(pickerSearch.toLowerCase()) ?? false) ||
          (t.sync_name?.toLowerCase().includes(pickerSearch.toLowerCase()) ?? false),
      )
    : pickerTracks;

  return {
    pickerOpen,
    pickerTracks,
    pickerLoading,
    pickerSearch,
    setPickerSearch,
    pickerError,
    fetchPickerTracks,
    openPicker,
    closePicker,
    selectFromPicker,
    filteredPickerTracks,
  };
}

export type TrackPickerState = ReturnType<typeof useTrackPicker>;
