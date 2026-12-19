import { afterEach, describe, expect, it } from "vitest";

import {
  getIntervalLabel,
  getSourceLabel,
  getSourceOptions,
  resetSourceCatalog,
  SCHEDULE_INTERVALS,
  setSourceCatalog,
} from "./presentation";

afterEach(() => resetSourceCatalog());

describe("source presentation", () => {
  it("falls back to the known labels before the catalog loads", () => {
    expect(getSourceLabel("youtube_music")).toBe("YouTube Music");
    expect(getSourceLabel("deezer")).toBe("Deezer");
  });

  it("prefers the /sources catalog names", () => {
    setSourceCatalog([{ id: "youtube_music", name: "YT Music (registry)" }]);
    expect(getSourceLabel("youtube_music")).toBe("YT Music (registry)");
    expect(getSourceOptions()).toContainEqual({
      value: "youtube_music",
      label: "YT Music (registry)",
    });
  });

  it("includes catalog-only sources and falls back to the raw id for hostile keys", () => {
    setSourceCatalog([{ id: "new_source", name: "New Source" }]);
    expect(getSourceOptions()).toContainEqual({ value: "new_source", label: "New Source" });
    for (const key of ["toString", "constructor", "__proto__", "hasOwnProperty"]) {
      expect(getSourceLabel(key)).toBe(key);
    }
  });

  it("resets to the fallback map when the catalog is cleared", () => {
    setSourceCatalog([{ id: "youtube_music", name: "YT Music (registry)" }]);
    resetSourceCatalog();
    expect(getSourceLabel("youtube_music")).toBe("YouTube Music");
  });
});

describe("interval presentation", () => {
  it("keeps the compact labels for lists and the long ones for the form", () => {
    const every6h = SCHEDULE_INTERVALS.find((option) => option.value === "every_6h");
    expect(every6h?.label).toBe("Every 6 hours");
    expect(getIntervalLabel("every_6h")).toBe("Every 6h");
  });

  it("renders hostile prototype keys verbatim", () => {
    for (const key of ["toString", "constructor", "__proto__", "hasOwnProperty"]) {
      expect(getIntervalLabel(key)).toBe(key);
    }
  });
});
