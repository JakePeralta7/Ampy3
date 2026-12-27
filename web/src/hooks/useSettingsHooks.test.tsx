import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { type AppSettings, settingsAPI, type TargetInfo } from "../api/settings";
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
const testSource = vi.mocked(settingsAPI.testSource);
const testTarget = vi.mocked(settingsAPI.testTarget);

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

const JELLYFIN_TARGET: TargetInfo = {
  id: "Jellyfin",
  name: "Jellyfin",
  display_name: "Jellyfin",
  required_keys: ["jellyfin_server_url"],
  sensitive_keys: ["jellyfin_api_key"],
  config_fields: [
    {
      key: "jellyfin_server_url",
      label: "Jellyfin server URL",
      type: "text",
      sensitive: false,
      required: true,
    },
    {
      key: "jellyfin_api_key",
      label: "API key",
      type: "password",
      sensitive: true,
      required: false,
    },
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
    testSource.mockResolvedValue({ ok: true });
    testTarget.mockResolvedValue({ ok: true });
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

  it("useSources discard drops a typed auth draft and timeout edit", async () => {
    const { result } = renderHook(() => useSources(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.loading).toBe(false));
    await waitFor(() => expect(result.current.values.yt_dlp_timeout).toBe("60"));

    act(() => result.current.setField("ytmusic_auth", "headers-json"));
    act(() => result.current.setField("yt_dlp_timeout", "45"));
    expect(result.current.hasChanges).toBe(true);

    act(() => result.current.discard());

    expect(result.current.values.ytmusic_auth).toBe("");
    expect(result.current.values.yt_dlp_timeout).toBe("60");
    expect(result.current.hasChanges).toBe(false);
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

  it("useSources preserves a dirty poll draft while advancing the baseline", async () => {
    getSettings.mockResolvedValue(makeSettings({ yt_dlp_timeout: 60 }));
    const { result } = renderHook(() => useSources(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.values.yt_dlp_timeout).toBe("60"));

    getSettings.mockResolvedValue(makeSettings({ yt_dlp_timeout: 75 }));
    await act(async () => {
      await result.current.refresh();
    });
    await waitFor(() => expect(result.current.values.yt_dlp_timeout).toBe("75"));

    act(() => result.current.setField("yt_dlp_timeout", "45"));
    getSettings.mockResolvedValue(makeSettings({ yt_dlp_timeout: 90 }));
    await act(async () => {
      await result.current.refresh();
    });
    await waitFor(() => expect(result.current.original.yt_dlp_timeout).toBe("90"));
    // Dirty edit wins over the poll; the baseline still advances, so discard
    // restores the newest server snapshot.
    expect(result.current.values.yt_dlp_timeout).toBe("45");
    act(() => result.current.discard());
    expect(result.current.values.yt_dlp_timeout).toBe("90");
    expect(result.current.hasChanges).toBe(false);
  });

  it("useSources testAuth tracks pass/fail results and reports failures", async () => {
    const { result } = renderHook(() => useSources(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.loading).toBe(false));

    act(() => result.current.setField("ytmusic_auth", "headers-json"));
    testSource.mockResolvedValueOnce({ ok: true });
    await act(async () => {
      await result.current.testAuth();
    });
    expect(testSource).toHaveBeenCalledWith("youtube_music", "headers-json");
    expect(result.current.testResult).toBe("pass");
    expect(result.current.testing).toBe(false);

    testSource.mockResolvedValueOnce({ ok: false, error: "invalid headers" });
    await act(async () => {
      await result.current.testAuth();
    });
    expect(result.current.testResult).toBe("fail");
    expect(toastError).toHaveBeenCalledWith("invalid headers");

    // Editing the auth field clears the stale test result.
    act(() => result.current.setField("ytmusic_auth", "changed"));
    expect(result.current.testResult).toBeNull();
  });

  it("useTargets preserves dirty edits across a poll and discards one card only", async () => {
    listTargets.mockResolvedValue([PLEX_TARGET, JELLYFIN_TARGET]);
    const { result } = renderHook(() => useTargets(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.values.plex_host).toBe("http://plex:32400"));
    expect(result.current.values.jellyfin_server_url).toBe("");

    act(() => result.current.setField("plex_host", "http://edited-plex:32400"));
    act(() => result.current.setField("jellyfin_server_url", "http://edited-jf:8096"));
    getSettings.mockResolvedValue(
      makeSettings({
        plex_host: "http://polled-plex:32400",
        jellyfin_server_url: "http://polled-jf:8096",
      }),
    );
    await act(async () => {
      await result.current.refresh();
    });
    await waitFor(() => expect(result.current.original.plex_host).toBe("http://polled-plex:32400"));
    expect(result.current.original.jellyfin_server_url).toBe("http://polled-jf:8096");
    expect(result.current.values.plex_host).toBe("http://edited-plex:32400");
    expect(result.current.values.jellyfin_server_url).toBe("http://edited-jf:8096");

    act(() => result.current.discard("Plex"));
    expect(result.current.values.plex_host).toBe("http://polled-plex:32400");
    expect(result.current.values.jellyfin_server_url).toBe("http://edited-jf:8096");
  });

  it("useTargets testConnection posts card fields and tracks the card result", async () => {
    const { result } = renderHook(() => useTargets(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.values.plex_host).toBe("http://plex:32400"));

    act(() => result.current.setField("plex_host", "http://other:32400"));
    act(() => result.current.setField("plex_token", "typed-secret"));
    await act(async () => {
      await result.current.testConnection("Plex");
    });
    expect(testTarget).toHaveBeenCalledWith("Plex", {
      plex_host: "http://other:32400",
      plex_token: "typed-secret",
    });
    expect(result.current.testResultById.Plex).toBe("pass");
    expect(result.current.testingById.Plex).toBe(false);

    testTarget.mockResolvedValueOnce({ ok: false, error: "auth rejected" });
    await act(async () => {
      await result.current.testConnection("Plex");
    });
    expect(result.current.testResultById.Plex).toBe("fail");
    expect(toastError).toHaveBeenCalledWith("auth rejected");

    act(() => result.current.discard("Plex"));
    expect(result.current.testResultById.Plex).toBeNull();
  });

  it("useTargets discard resets one card's typed secret and edits", async () => {
    const { result } = renderHook(() => useTargets(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.values.plex_host).toBe("http://plex:32400"));

    act(() => result.current.setField("plex_host", "http://other:32400"));
    act(() => result.current.setField("plex_token", "typed-secret"));

    act(() => result.current.discard("Plex"));

    expect(result.current.values.plex_host).toBe("http://plex:32400");
    expect(result.current.values.plex_token).toBe("");
  });

  it("useTargets surfaces a settings load failure inline (no toast)", async () => {
    getSettings.mockRejectedValue(new Error("boom"));
    const { result } = renderHook(() => useTargets(), { wrapper: freshWrapper() });

    await waitFor(() => expect(result.current.error).toBe("boom"));
    expect(toastError).not.toHaveBeenCalled();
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
