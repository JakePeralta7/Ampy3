import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { server } from "../test/server";
import { type ScheduledSync, scheduledSyncsAPI } from "./schedules";

// MSW exemplar: new HTTP tests stub the wire with MSW (server from
// src/test/server.ts, lifecycle in src/test/setup.ts) and drive the real
// client. Older fetch-stub tests are grandfathered.
describe("scheduledSyncsAPI.listScheduledSyncs (MSW)", () => {
  it("resolves the schedules list through the real client", async () => {
    const syncs: ScheduledSync[] = [
      {
        id: 3,
        source: "youtube_music",
        target_ids: ["11"],
        source_url: "https://music.youtube.com/playlist?list=PLexample",
        target_playlist_name: "Favourites",
        schedule_interval: "daily",
        is_active: true,
        last_synced_at: "2026-12-13T04:00:00Z",
        next_sync_at: "2026-12-14T04:00:00Z",
        created_at: "2026-12-01T04:00:00Z",
        updated_at: "2026-12-13T04:00:00Z",
        error_message: null,
        status: "idle",
      },
    ];
    server.use(http.get("/api/v1/schedules/", () => HttpResponse.json(syncs)));

    await expect(scheduledSyncsAPI.listScheduledSyncs()).resolves.toEqual(syncs);
  });
});
