import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { TestResponse } from "../../api/rules";
import type { UnmatchedTrack } from "../../api/syncs";
import { TestPanel } from "./TestPanel";

const testMock = vi.fn();
const getUnmatchedMock = vi.fn();

vi.mock("../../api/rules", () => ({
  matchRulesAPI: { test: (...args: unknown[]) => testMock(...args) },
}));

vi.mock("../../api/syncs", () => ({
  syncsAPI: { getUnmatchedTracks: (...args: unknown[]) => getUnmatchedMock(...args) },
}));

function unmatchedTrack(title: string): UnmatchedTrack {
  return {
    sync_id: 7,
    sync_name: "Synced playlist",
    source_title: title,
    source_artist: "The Artist",
    source_album: "The Album",
    source_duration_ms: 200_000,
  };
}

function testResponseWithMatch(
  stepType: string,
  out: unknown,
  overallMatched = out != null,
): TestResponse {
  return {
    matches: [
      {
        rule_id: 1,
        rule_name: "Rule One",
        rule_priority: 0,
        matched: overallMatched,
        result: overallMatched ? { title: "Song", item_id: "42" } : null,
      },
    ],
    traces: [
      {
        rule_id: 1,
        rule_name: "Rule One",
        rule_priority: 0,
        steps: [
          {
            node_id: "match",
            node_type: stepType,
            config: {},
            inputs: {},
            outputs: { out },
          },
        ],
      },
    ],
    match_results: [],
  };
}

describe("TestPanel", () => {
  beforeEach(() => {
    testMock.mockReset();
    getUnmatchedMock.mockReset();
  });

  it("refetches unmatched tracks on every picker open/refresh (no fetch-once staleness)", async () => {
    getUnmatchedMock
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([unmatchedTrack("Fresh Song")]);

    render(<TestPanel ruleId={1} />);

    fireEvent.click(screen.getByRole("button", { name: /Pick from unmatched tracks/i }));
    expect(await screen.findByText("No unmatched tracks found")).toBeInTheDocument();
    expect(getUnmatchedMock).toHaveBeenCalledTimes(1);

    // A second track appears upstream; refresh must pick it up.
    fireEvent.click(screen.getByRole("button", { name: /Refresh unmatched tracks/i }));
    expect(await screen.findByText("Fresh Song")).toBeInTheDocument();
    expect(getUnmatchedMock).toHaveBeenCalledTimes(2);

    // Closing and reopening also refetches.
    getUnmatchedMock.mockResolvedValueOnce([]);
    fireEvent.click(screen.getByRole("button", { name: /Close picker/i }));
    fireEvent.click(screen.getByRole("button", { name: /Pick from unmatched tracks/i }));
    await waitFor(() => expect(getUnmatchedMock).toHaveBeenCalledTimes(3));
  });

  it("detects a match from real match node types in traces", async () => {
    testMock.mockResolvedValue(testResponseWithMatch("match_fuzzy", { title: "Song" }));

    render(<TestPanel ruleId={1} />);
    fireEvent.change(screen.getByPlaceholderText("Song title"), {
      target: { value: "Song" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Run Test/i }));

    // Trace header badge + expanded step both report the match.
    expect((await screen.findAllByText("Matched")).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("match_fuzzy")).toBeInTheDocument();
  });

  it("does not report a match for the phantom compare type", async () => {
    // Overall result unmatched too, isolating the trace-badge logic.
    testMock.mockResolvedValue(testResponseWithMatch("compare", { title: "Song" }, false));

    render(<TestPanel ruleId={1} />);
    fireEvent.change(screen.getByPlaceholderText("Song title"), {
      target: { value: "Song" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Run Test/i }));

    expect(await screen.findByText("compare")).toBeInTheDocument();
    // Trace badge (and card) read "No match"; no Matched chip for compare.
    expect(screen.getAllByText("No match").length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText("Matched")).not.toBeInTheDocument();
  });
});
