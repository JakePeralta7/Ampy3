import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { QUERY_KEYS } from "../api/query-keys";
import type { AppSettings } from "../api/settings";
import { onUnauthorized } from "../lib/authEvents";
import { server } from "../test/server";
import {
  invalidateSetupProbes,
  primeSetupProbes,
  useSettingsProbe,
  useSetupStatusProbe,
} from "./useSetupProbes";

// Probe semantics over the real client/MSW (the deleted hand-rolled
// cache tests' replacement): success cached across mounts with no
// refetch, failures never cached, 401s suppressed from the global
// unauthorized bounce, prime/invalidate driving both probe keys.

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

const SETTINGS = { secret_key_set: true, require_auth: true } as AppSettings;

describe("setup probes (TanStack)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("setup-status success is cached across remounts without a refetch", async () => {
    let calls = 0;
    server.use(
      http.get("/api/v1/settings/setup-status", () => {
        calls += 1;
        return HttpResponse.json({ secret_key_set: true });
      }),
    );

    const first = renderHook(() => useSetupStatusProbe(), { wrapper: freshWrapper() });
    await waitFor(() => expect(first.result.current.data?.secret_key_set).toBe(true));
    first.unmount();

    const second = renderHook(() => useSetupStatusProbe(), { wrapper: Wrapper });
    expect(second.result.current.data?.secret_key_set).toBe(true);
    expect(calls).toBe(1);
  });

  it("settings probe failure is not cached and suppresses the unauthorized bounce on 401", async () => {
    const onUnauth = vi.fn();
    const unsubscribe = onUnauthorized(onUnauth);
    let calls = 0;
    server.use(
      http.get("/api/v1/settings/", () => {
        calls += 1;
        return HttpResponse.json({ detail: "unauthenticated" }, { status: 401 });
      }),
    );

    const { result } = renderHook(() => useSettingsProbe(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.error).not.toBeNull());

    expect(result.current.data).toBeUndefined();
    expect(clientHolder.current.getQueryData(QUERY_KEYS.settingsProbe)).toBeUndefined();
    expect(onUnauth).not.toHaveBeenCalled();

    server.use(
      http.get("/api/v1/settings/", () => {
        calls += 1;
        return HttpResponse.json(SETTINGS);
      }),
    );
    await act(async () => {
      await result.current.refetch();
    });
    await waitFor(() => expect(result.current.data?.secret_key_set).toBe(true));
    expect(calls).toBe(2);
    unsubscribe();
  });

  it("prime answers both probes without a request; invalidate refetches them", async () => {
    let statusCalls = 0;
    server.use(
      http.get("/api/v1/settings/setup-status", () => {
        statusCalls += 1;
        return HttpResponse.json({ secret_key_set: false });
      }),
    );

    const wrapper = freshWrapper();
    primeSetupProbes(clientHolder.current, SETTINGS);

    const status = renderHook(() => useSetupStatusProbe(), { wrapper });
    const settings = renderHook(() => useSettingsProbe(), { wrapper });

    await waitFor(() => expect(status.result.current.data?.secret_key_set).toBe(true));
    await waitFor(() => expect(settings.result.current.data?.secret_key_set).toBe(true));
    expect(statusCalls).toBe(0);

    await act(async () => {
      invalidateSetupProbes(clientHolder.current);
    });
    await waitFor(() => expect(status.result.current.data?.secret_key_set).toBe(false));
    expect(statusCalls).toBeGreaterThan(0);
  });
});
