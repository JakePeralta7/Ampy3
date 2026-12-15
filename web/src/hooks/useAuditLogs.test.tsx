import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type AuditLogEntry, auditLogsAPI } from "../api/audit";
import { createQueryClient } from "../api/query-client";
import { useAuditLogs } from "./useAuditLogs";

vi.mock("../api/audit", () => ({
  auditLogsAPI: { list: vi.fn() },
}));

const listMock = vi.mocked(auditLogsAPI.list);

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

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

const clientHolder: { current: ReturnType<typeof createTestClient> } = {
  current: createTestClient(),
};

function Wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={clientHolder.current}>{children}</QueryClientProvider>;
}

function freshWrapper() {
  clientHolder.current = createTestClient();
  return Wrapper;
}

describe("useAuditLogs (TanStack)", () => {
  beforeEach(() => {
    listMock.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("loads entries and total", async () => {
    listMock.mockResolvedValue({ logs: [entry(1), entry(2)], total: 2, limit: 100, offset: 0 });
    const { result } = renderHook(() => useAuditLogs(100), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.logs).toHaveLength(2);
    expect(result.current.total).toBe(2);
    expect(result.current.error).toBeNull();
    expect(listMock).toHaveBeenCalledWith({ limit: 100 }, expect.any(AbortSignal));
  });

  it("renders an empty list for an empty response", async () => {
    listMock.mockResolvedValue({ logs: [], total: 0, limit: 100, offset: 0 });
    const { result } = renderHook(() => useAuditLogs(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.logs).toEqual([]);
    expect(result.current.total).toBe(0);
  });

  it("surfaces a load failure and clears it on a successful retry", async () => {
    listMock.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useAuditLogs(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(result.current.loading).toBe(false);

    listMock.mockResolvedValueOnce({ logs: [entry(3)], total: 1, limit: 100, offset: 0 });
    await act(async () => {
      await result.current.refresh();
    });

    await waitFor(() => expect(result.current.error).toBeNull());
    expect(result.current.logs).toHaveLength(1);
  });

  it("polls on the shared 30s cadence", async () => {
    vi.useFakeTimers();
    listMock.mockResolvedValue({ logs: [entry(1)], total: 1, limit: 100, offset: 0 });
    const { result } = renderHook(() => useAuditLogs(), { wrapper: freshWrapper() });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(result.current.logs).toHaveLength(1);
    const callsAfterLoad = listMock.mock.calls.length;

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });

    expect(listMock.mock.calls.length).toBeGreaterThan(callsAfterLoad);
  });
});
