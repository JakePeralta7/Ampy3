import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { UnmatchedTrack } from "../../api/syncs";
import { useTrackPicker } from "./useTrackPicker";

const { getUnmatchedMock } = vi.hoisted(() => ({ getUnmatchedMock: vi.fn() }));

vi.mock("../../api/syncs", () => ({
  syncsAPI: { getUnmatchedTracks: (...args: unknown[]) => getUnmatchedMock(...args) },
}));

function track(overrides: Partial<UnmatchedTrack> = {}): UnmatchedTrack {
  return {
    sync_id: 7,
    sync_name: "Synced playlist",
    source_title: "Song",
    source_artist: "Artist",
    source_album: "Album",
    source_duration_ms: 200_000,
    ...overrides,
  };
}

describe("useTrackPicker", () => {
  beforeEach(() => getUnmatchedMock.mockReset());

  it("opens the picker and fetches up to 100 unmatched tracks", async () => {
    getUnmatchedMock.mockResolvedValue([track()]);
    const { result } = renderHook(() => useTrackPicker({ onSelect: vi.fn() }));

    await act(async () => {
      await result.current.openPicker();
    });

    expect(getUnmatchedMock).toHaveBeenCalledWith(100);
    expect(result.current.pickerOpen).toBe(true);
    expect(result.current.pickerTracks).toHaveLength(1);
    expect(result.current.pickerLoading).toBe(false);
  });

  it("refetches on every refresh instead of serving a stale list", async () => {
    getUnmatchedMock.mockResolvedValueOnce([track({ source_title: "Old" })]);
    getUnmatchedMock.mockResolvedValueOnce([track({ source_title: "Fresh" })]);
    const { result } = renderHook(() => useTrackPicker({ onSelect: vi.fn() }));

    await act(async () => {
      await result.current.openPicker();
    });
    expect(result.current.pickerTracks[0]?.source_title).toBe("Old");

    await act(async () => {
      await result.current.fetchPickerTracks();
    });
    expect(getUnmatchedMock).toHaveBeenCalledTimes(2);
    expect(result.current.pickerTracks[0]?.source_title).toBe("Fresh");
  });

  it("filters by title, artist or sync name", async () => {
    getUnmatchedMock.mockResolvedValue([
      track({ sync_id: 1, source_title: "Alpha", source_artist: "One", sync_name: "S1" }),
      track({ sync_id: 2, source_title: "Beta", source_artist: "Two", sync_name: "S2" }),
    ]);
    const { result } = renderHook(() => useTrackPicker({ onSelect: vi.fn() }));
    await act(async () => {
      await result.current.openPicker();
    });

    act(() => result.current.setPickerSearch("alpha"));
    expect(result.current.filteredPickerTracks.map((t) => t.sync_id)).toEqual([1]);
    act(() => result.current.setPickerSearch("two"));
    expect(result.current.filteredPickerTracks.map((t) => t.sync_id)).toEqual([2]);
    act(() => result.current.setPickerSearch("s2"));
    expect(result.current.filteredPickerTracks.map((t) => t.sync_id)).toEqual([2]);
    act(() => result.current.setPickerSearch(""));
    expect(result.current.filteredPickerTracks).toHaveLength(2);
  });

  it("selects a track, closes the picker and clears the search", async () => {
    getUnmatchedMock.mockResolvedValue([track()]);
    const onSelect = vi.fn();
    const { result } = renderHook(() => useTrackPicker({ onSelect }));
    await act(async () => {
      await result.current.openPicker();
    });
    act(() => result.current.setPickerSearch("song"));

    act(() => result.current.selectFromPicker(result.current.pickerTracks[0]));
    expect(onSelect).toHaveBeenCalledWith(expect.objectContaining({ sync_id: 7 }));
    expect(result.current.pickerOpen).toBe(false);
    expect(result.current.pickerSearch).toBe("");
  });

  it("surfaces a fetch failure and empties the list", async () => {
    getUnmatchedMock.mockImplementationOnce(async () => {
      throw new Error("boom");
    });
    const { result } = renderHook(() => useTrackPicker({ onSelect: vi.fn() }));
    await act(async () => {
      await result.current.openPicker();
    });
    expect(result.current.pickerError).toBe("boom");
    expect(result.current.pickerTracks).toEqual([]);
    expect(result.current.pickerLoading).toBe(false);
  });
});
