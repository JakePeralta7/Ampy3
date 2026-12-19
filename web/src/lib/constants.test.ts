import { describe, expect, it } from "vitest";

import { getTargetLabel } from "./constants";

describe("platform labels", () => {
  it("resolves known ids", () => {
    expect(getTargetLabel("Plex")).toBe("Plex");
    expect(getTargetLabel("Jellyfin")).toBe("Jellyfin");
  });

  it("falls back to the raw id for hostile prototype keys", () => {
    for (const key of ["toString", "constructor", "__proto__", "hasOwnProperty"]) {
      expect(getTargetLabel(key)).toBe(key);
    }
  });
});
