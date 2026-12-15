import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";

import type { AuditLogEntry } from "../api/audit";
import { createQueryClient } from "../api/query-client";
import { server } from "../test/server";
import { AuditLogPage } from "./AuditLog";

// Router-level URL-state tests (T49): the real useAuditLogs hook +
// QueryClient drive AuditLogPage against an MSW window stub that
// mirrors the backend limit semantics (slice + total). A probe exposes
// the live location search and Back/Forward navigation so history
// behaviour (push vs no mount writes) is asserted, not assumed.

const TOTAL = 120;
const requestedLimits: string[] = [];

function entry(id: number): AuditLogEntry {
  return {
    id,
    event_type: "login",
    resource_type: null,
    resource_id: null,
    summary: `event ${id}`,
    details: null,
    created_at: "2026-01-01T00:00:00Z",
  };
}

function stubAuditLogs() {
  server.use(
    http.get("/api/v1/audit/logs", ({ request }) => {
      const url = new URL(request.url);
      const raw = url.searchParams.get("limit") ?? "";
      requestedLimits.push(raw);
      const limit = raw ? Number(raw) : 100;
      const logs = Array.from({ length: Math.min(limit, TOTAL) }, (_, i) => entry(i + 1));
      return HttpResponse.json({ logs, total: TOTAL, limit, offset: 0 });
    }),
  );
}

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

function RouteProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return (
    <div>
      <output data-testid="location-search">{location.search}</output>
      <button type="button" onClick={() => navigate(-1)}>
        Probe back
      </button>
      <button type="button" onClick={() => navigate(1)}>
        Probe forward
      </button>
    </div>
  );
}

function renderAt(entryPath: string) {
  const client = createTestClient();
  const utils = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entryPath]}>
        <AuditLogPage />
        <RouteProbe />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...utils, client };
}

async function expectCounter(showingLast: number) {
  const counter = await screen.findByText(/total entries/);
  await waitFor(() =>
    expect(counter).toHaveTextContent(`${TOTAL} total entries (showing last ${showingLast})`),
  );
}

function probeSearch(): string {
  return screen.getByTestId("location-search").textContent ?? "";
}

function limitSelect() {
  return screen.getByLabelText("Show last");
}

describe("AuditLogPage URL state", () => {
  beforeEach(() => {
    requestedLimits.length = 0;
    stubAuditLogs();
  });

  it("deep-link ?limit=50 loads that window, writes nothing on mount, and keys the query by 50", async () => {
    const { client } = renderAt("/audit?limit=50");

    await expectCounter(50);
    expect(requestedLimits).toEqual(["50"]);
    expect(limitSelect()).toHaveValue("50");
    expect(probeSearch()).toBe("?limit=50");
    expect(
      client
        .getQueryCache()
        .getAll()
        .map((q) => q.queryKey),
    ).toContainEqual(["audit-logs", 50]);
    // Table cell + narrow card both render the summary in jsdom.
    expect(screen.getAllByText("event 1").length).toBeGreaterThan(0);
  });

  it("default mount (no params) fetches limit 100 and writes no params", async () => {
    const { client } = renderAt("/audit");

    await expectCounter(100);
    expect(requestedLimits).toEqual(["100"]);
    expect(limitSelect()).toHaveValue("100");
    expect(probeSearch()).toBe("");
    expect(
      client
        .getQueryCache()
        .getAll()
        .map((q) => q.queryKey),
    ).toContainEqual(["audit-logs", 100]);
  });

  it("selector changes push; default is canonical absence; Back/Forward restore each window", async () => {
    renderAt("/audit");
    await expectCounter(100);

    fireEvent.change(limitSelect(), { target: { value: "50" } });
    await expectCounter(50);
    expect(probeSearch()).toBe("?limit=50");
    expect(requestedLimits).toEqual(["100", "50"]);
    expect(limitSelect()).toHaveValue("50");

    fireEvent.change(limitSelect(), { target: { value: "100" } });
    await expectCounter(100);
    expect(probeSearch()).toBe("");
    expect(limitSelect()).toHaveValue("100");

    // Push history: Back walks 100 -> 50 -> default, Forward returns.
    fireEvent.click(screen.getByRole("button", { name: "Probe back" }));
    await waitFor(() => expect(probeSearch()).toBe("?limit=50"));
    await expectCounter(50);
    expect(limitSelect()).toHaveValue("50");

    fireEvent.click(screen.getByRole("button", { name: "Probe back" }));
    await waitFor(() => expect(probeSearch()).toBe(""));
    await expectCounter(100);
    expect(limitSelect()).toHaveValue("100");

    fireEvent.click(screen.getByRole("button", { name: "Probe forward" }));
    await waitFor(() => expect(probeSearch()).toBe("?limit=50"));
    await expectCounter(50);
    expect(limitSelect()).toHaveValue("50");
  });

  it.each(["abc", "0", "-5", "2.5", "37", "999", ""])(
    "invalid ?limit=%s falls back to the default 100 without rewriting the URL",
    async (raw) => {
      renderAt(`/audit?limit=${raw}`);

      await expectCounter(100);
      expect(requestedLimits).toEqual(["100"]);
      expect(limitSelect()).toHaveValue("100");
      expect(probeSearch()).toBe(`?limit=${raw}`);
    },
  );

  it("explicit ?limit=100 is left untouched on mount and survives a Back round-trip", async () => {
    renderAt("/audit?limit=100");
    await expectCounter(100);
    expect(probeSearch()).toBe("?limit=100");

    fireEvent.change(limitSelect(), { target: { value: "50" } });
    await expectCounter(50);
    expect(probeSearch()).toBe("?limit=50");

    fireEvent.click(screen.getByRole("button", { name: "Probe back" }));
    await waitFor(() => expect(probeSearch()).toBe("?limit=100"));
    await expectCounter(100);
    expect(limitSelect()).toHaveValue("100");
  });

  it("valid co-params survive derivation fallback and selector writes (merge, not replace-all)", async () => {
    renderAt("/audit?limit=abc&utm_source=probe");
    await expectCounter(100);
    expect(probeSearch()).toBe("?limit=abc&utm_source=probe");

    fireEvent.change(limitSelect(), { target: { value: "200" } });
    await waitFor(() => expect(probeSearch()).toContain("utm_source=probe"));
    const params = new URLSearchParams(probeSearch());
    expect(params.get("limit")).toBe("200");
    expect(params.get("utm_source")).toBe("probe");
    // min(200, TOTAL) window: the external counter clamps to total.
    await expectCounter(TOTAL);
    expect(requestedLimits).toEqual(["100", "200"]);
  });
});
