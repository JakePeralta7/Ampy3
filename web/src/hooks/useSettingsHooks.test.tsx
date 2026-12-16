import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { type AppSettings, settingsAPI, type TargetInfo } from "../api/settings";
import { useNetworkSettings } from "./useNetworkSettings";
import { useSources } from "./useSources";
import { useConfiguredTargets, useTargets } from "./useTargets";

vi.mock("../api/settings", () => ({
  settingsAPI: {
    getSettings: vi.fn(),
    updateSettings: vi.fn(),
    listTargets: vi.fn(),
    getConfiguredTargets: vi.fn(),
    testSource: vi.fn(),
    testTarget: vi.fn(),
  },
}));

const toastSuccess = vi.fn();
const toastError = vi.fn();
vi.mock("sonner", () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}));

const getSettings = vi.mocked(settingsAPI.getSettings);
const updateSettings = vi.mocked(settingsAPI.updateSettings);
const listTargets = vi.mocked(settingsAPI.listTargets);
const getConfiguredTargets = vi.mocked(settingsAPI.getConfiguredTargets);

function makeSettings(overrides: Partial<AppSettings> = {}): AppSettings {
  return {
    plex_host: "http://plex:32400",
    plex_token_set: true,
    jellyfin_server_url: "",
    jellyfin_api_key_set: false,
    jellyfin_user_id: "",
    ytmusic_auth_set: true,
    yt_dlp_timeout: 60,
    celery_log_level: "info",
    log_format: "json",
    celery_worker_concurrency: 1,
    db_pool_timeout_seconds: 30,
    db_statement_timeout_ms: 60000,
    source_playlist_cache_ttl_seconds: 300,
    explore_cache_ttl_seconds: 60,
    session_ttl_hours: 24,
    max_bulk_operations: 100,
    behind_proxy: false,
    trusted_proxies: [],
    require_auth: true,
    app_url: "",
    plex_client_id: "",
    secret_key_set: true,
    ...overrides,
  } as AppSettings;
}

const PLEX_TARGET: TargetInfo = {
  id: "Plex",
  name: "Plex",
  display_name: "Plex",
  required_keys: ["plex_host"],
  sensitive_keys: ["plex_token"],
  config_fields: [
    { key: "plex_host", label: "Plex host", type: "text", sensitive: false, required: true },
    { key: "plex_token", label: "Token", type: "password", sensitive: true, required: false },
  ],
};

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

describe("settings hooks (TanStack)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    getSettings.mockResolvedValue(makeSettings());
    updateSettings.mockResolvedValue(makeSettings());
    listTargets.mockResolvedValue([PLEX_TARGET]);
    getConfiguredTargets.mockResolvedValue(["Plex"]);
  });

  it("useSources loads values and clears a load error on retry", async () => {
    getSettings.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useSources(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(result.current.loading).toBe(false);

    getSettings.mockResolvedValue(makeSettings({ yt_dlp_timeout: 45 }));
    await act(async () => {
      await result.current.refresh();
    });

    await waitFor(() => expect(result.current.error).toBeNull());
    expect(result.current.values.yt_dlp_timeout).toBe("45");
    expect(result.current.authSet).toBe(true);
  });

  it("useSources save posts the auth payload, patches the form, and toasts", async () => {
    const { result } = renderHook(() => useSources(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.loading).toBe(false));
    await waitFor(() => expect(result.current.values.yt_dlp_timeout).toBe("60"));

    act(() => result.current.setField("ytmusic_auth", "headers-json"));
    await act(async () => {
      await result.current.save();
    });

    expect(updateSettings).toHaveBeenCalledWith({ ytmusic_auth: "headers-json" });
    expect(result.current.values.ytmusic_auth).toBe("");
    expect(toastSuccess).toHaveBeenCalledWith("YouTube Music settings saved");
  });

  it("useTargets loads metadata + values and save invalidates the settings query", async () => {
    const { result } = renderHook(() => useTargets(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.targets).toHaveLength(1));
    await waitFor(() => expect(result.current.values.plex_host).toBe("http://plex:32400"));
    expect(result.current.configuredById.Plex).toBe(true);

    const settingsCallsBefore = getSettings.mock.calls.length;
    act(() => result.current.setField("plex_host", "http://other:32400"));
    await act(async () => {
      await result.current.save("Plex");
    });

    expect(updateSettings).toHaveBeenCalledWith({ plex_host: "http://other:32400" });
    await waitFor(() => expect(getSettings.mock.calls.length).toBeGreaterThan(settingsCallsBefore));
    expect(toastSuccess).toHaveBeenCalledWith("Plex settings saved");
  });

  it("useTargets surfaces a settings load failure inline (no toast)", async () => {
    getSettings.mockRejectedValue(new Error("boom"));
    const { result } = renderHook(() => useTargets(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(toastError).not.toHaveBeenCalled();
  });

  it("useNetworkSettings toasts a load failure once and seeds on success", async () => {
    getSettings.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useNetworkSettings(), { wrapper: freshWrapper() });

    await waitFor(() => expect(toastError).toHaveBeenCalledTimes(1));
    expect(toastError).toHaveBeenCalledWith("Failed to load network settings: boom");
    expect(result.current.loading).toBe(false);

    getSettings.mockResolvedValue(
      makeSettings({ behind_proxy: true, trusted_proxies: ["10.0.0.0/8"] }),
    );
    const second = renderHook(() => useNetworkSettings(), { wrapper: freshWrapper() });
    await waitFor(() => expect(second.result.current.values.behind_proxy).toBe(true));
    expect(second.result.current.values.trusted_proxies).toEqual(["10.0.0.0/8"]);
  });

  it("useNetworkSettings save posts values and toasts the restart copy", async () => {
    const { result } = renderHook(() => useNetworkSettings(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.loading).toBe(false));

    act(() => result.current.setField("behind_proxy", true));
    await act(async () => {
      await result.current.save();
    });

    expect(updateSettings).toHaveBeenCalledWith(expect.objectContaining({ behind_proxy: true }));
    expect(toastSuccess).toHaveBeenCalledWith(
      "Network settings saved. Restart required for changes to take effect.",
    );
  });

  it("useConfiguredTargets returns targets and falls back to empty on failure", async () => {
    const { result } = renderHook(() => useConfiguredTargets(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.targets).toEqual(["Plex"]));
    expect(result.current.loading).toBe(false);

    getConfiguredTargets.mockRejectedValueOnce(new Error("boom"));
    const second = renderHook(() => useConfiguredTargets(), { wrapper: freshWrapper() });
    await waitFor(() => expect(second.result.current.loading).toBe(false));
    expect(second.result.current.targets).toEqual([]);
  });
});
