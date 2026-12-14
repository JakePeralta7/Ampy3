import { describe, expect, it } from "vitest";

import { POLLING_CONFIG } from "./pollingConfig";

describe("POLLING_CONFIG", () => {
  it("keeps every cadence value unchanged (relocation only)", () => {
    expect(POLLING_CONFIG).toEqual({
      DEFAULT_INTERVAL: 30_000,
      EXPLORE_CACHE_TTL: 60_000,
      SYNC_HISTORY_ACTIVE_INTERVAL: 2_000,
      SYNC_HISTORY_IDLE_INTERVAL: 10_000,
      SCHEDULED_FAST_POLL_INTERVAL: 3_000,
      SCHEDULED_FAST_POLL_WINDOW: 60_000,
    });
  });
});
