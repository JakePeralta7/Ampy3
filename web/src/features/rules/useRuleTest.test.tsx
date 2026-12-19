import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { TestResponse } from "../../api/rules";
import { useRuleTest } from "./useRuleTest";

const { testMock } = vi.hoisted(() => ({ testMock: vi.fn() }));

vi.mock("../../api/rules", () => ({
  matchRulesAPI: { test: (...args: unknown[]) => testMock(...args) },
}));

function testResponse(overrides: Partial<TestResponse> = {}): TestResponse {
  return {
    matches: [
      { rule_id: 1, rule_name: "Rule One", rule_priority: 0, matched: true, result: null },
      { rule_id: 2, rule_name: "Rule Two", rule_priority: 1, matched: false, result: null },
    ],
    traces: [
      {
        rule_id: 1,
        rule_name: "Rule One",
        rule_priority: 0,
        steps: [
          { node_id: "match", node_type: "match_fuzzy", config: {}, inputs: {}, outputs: {} },
        ],
      },
    ],
    match_results: [],
    ...overrides,
  };
}

describe("useRuleTest", () => {
  beforeEach(() => testMock.mockReset());

  it("runs the test with the entered track and expands every matching trace", async () => {
    testMock.mockResolvedValue(testResponse());
    const { result } = renderHook(() => useRuleTest({ ruleId: 7 }));

    act(() => {
      result.current.setTitle("Song");
      result.current.setArtist("Artist");
      result.current.setAlbum("Album");
      result.current.setTargetId("Jellyfin");
    });
    await act(async () => {
      await result.current.handleRun();
    });

    expect(testMock).toHaveBeenCalledWith(
      { title: "Song", artist_name: "Artist", album_name: "Album" },
      [7],
      "Jellyfin",
    );
    expect(result.current.result).not.toBeNull();
    expect([...result.current.expandedTraces]).toEqual([1, 2]);
    expect(result.current.matchedCount).toBe(1);
    expect(result.current.totalRules).toBe(2);
    expect(result.current.hasResults).toBe(true);
    expect(result.current.loading).toBe(false);
  });

  it("omits rule ids and a blank album", async () => {
    testMock.mockResolvedValue(testResponse());
    const { result } = renderHook(() => useRuleTest({ ruleId: null }));
    act(() => result.current.setTitle("Song"));
    await act(async () => {
      await result.current.handleRun();
    });
    expect(testMock).toHaveBeenCalledWith(
      { title: "Song", artist_name: "", album_name: undefined },
      undefined,
      "Plex",
    );
  });

  it("clears the result and reports the error when the request fails", async () => {
    testMock.mockImplementationOnce(async () => {
      throw new Error("network down");
    });
    const { result } = renderHook(() => useRuleTest({ ruleId: 1 }));
    act(() => result.current.setTitle("Song"));
    await act(async () => {
      await result.current.handleRun();
    });
    expect(result.current.error).toBe("network down");
    expect(result.current.result).toBeNull();
    expect(result.current.hasResults).toBe(false);
  });

  it("runs on Enter only when a title is present", async () => {
    testMock.mockResolvedValue(testResponse());
    const { result } = renderHook(() => useRuleTest({ ruleId: 1 }));
    const keyEvent = { key: "Enter" } as React.KeyboardEvent;

    act(() => result.current.handleKeyDown(keyEvent));
    expect(testMock).not.toHaveBeenCalled();

    act(() => result.current.setTitle("Song"));
    await act(async () => {
      result.current.handleKeyDown(keyEvent);
    });
    expect(testMock).toHaveBeenCalledTimes(1);
  });

  it("toggles trace and step expansion and clears results", async () => {
    testMock.mockResolvedValue(testResponse());
    const { result } = renderHook(() => useRuleTest({ ruleId: 1 }));
    act(() => result.current.setTitle("Song"));
    await act(async () => {
      await result.current.handleRun();
    });

    act(() => result.current.toggleTrace(1));
    expect(result.current.expandedTraces.has(1)).toBe(false);
    act(() => result.current.toggleTrace(1));
    expect(result.current.expandedTraces.has(1)).toBe(true);

    act(() => result.current.toggleStep("1-match"));
    expect(result.current.expandedSteps.has("1-match")).toBe(true);
    act(() => result.current.toggleStep("1-match"));
    expect(result.current.expandedSteps.has("1-match")).toBe(false);

    act(() => result.current.handleClear());
    expect(result.current.result).toBeNull();
    expect(result.current.expandedTraces.size).toBe(0);
  });

  it("fills the track inputs from a picked track", () => {
    const { result } = renderHook(() => useRuleTest({ ruleId: 1 }));
    act(() =>
      result.current.applyTrack({
        source_title: "Picked",
        source_artist: "Artist",
        source_album: "Album",
      }),
    );
    expect(result.current.title).toBe("Picked");
    expect(result.current.artist).toBe("Artist");
    expect(result.current.album).toBe("Album");

    act(() =>
      result.current.applyTrack({ source_title: null, source_artist: null, source_album: null }),
    );
    expect(result.current.title).toBe("");
    expect(result.current.artist).toBe("");
    expect(result.current.album).toBe("");
  });
});
