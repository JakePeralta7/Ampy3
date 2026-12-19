import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { settingsAPI } from "../api/settings";
import { makeApiError } from "../test/apiError";
import { useSettingsForm } from "./useSettingsForm";

vi.mock("../api/settings", () => ({
  settingsAPI: {
    getSettings: vi.fn(),
    updateSettings: vi.fn(),
  },
}));

const getSettings = vi.mocked(settingsAPI.getSettings);
const updateSettings = vi.mocked(settingsAPI.updateSettings);

const SETTINGS = {
  app_url: "https://ampy3.example.com",
  plex_client_id: "client",
} as Awaited<ReturnType<typeof settingsAPI.getSettings>>;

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

describe("useSettingsForm", () => {
  beforeEach(() => {
    getSettings.mockReset().mockResolvedValue(SETTINGS);
    updateSettings.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("loads the picked fields", async () => {
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.values).toEqual({ app_url: "https://ampy3.example.com" });
  });

  it("saves the built payload and flashes success", async () => {
    vi.useFakeTimers();
    updateSettings.mockResolvedValue(SETTINGS);
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    act(() => result.current.setField("app_url", "https://new.example.com"));
    expect(result.current.values?.app_url).toBe("https://new.example.com");

    let saved = false;
    await act(async () => {
      saved = await result.current.save((values) => ({
        app_url: String(values.app_url),
      }));
    });

    expect(saved).toBe(true);
    expect(updateSettings).toHaveBeenCalledWith({ app_url: "https://new.example.com" });
    expect(result.current.success).toBe(true);

    // The success banner clears itself.
    await act(async () => {
      vi.advanceTimersByTime(3000);
    });
    expect(result.current.success).toBe(false);
  });

  it("keeps the form usable and reports the error when saving fails", async () => {
    updateSettings.mockRejectedValue(new Error("backend down"));
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.values?.app_url).toBe("https://ampy3.example.com"));

    let saved = true;
    await act(async () => {
      saved = await result.current.save(() => ({ app_url: "x" }));
    });

    expect(saved).toBe(false);
    expect(result.current.error).toContain("backend down");
    expect(result.current.values?.app_url).toBe("https://ampy3.example.com");
  });

  it("clears a load error when reload succeeds", async () => {
    getSettings.mockRejectedValueOnce(new Error("backend down"));
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.error).toContain("backend down"));
    expect(result.current.values).toBeNull();

    await act(async () => {
      await result.current.reload();
    });

    await waitFor(() => expect(result.current.error).toBeNull());
    expect(result.current.values).toEqual({ app_url: "https://ampy3.example.com" });
  });

  it("exposes restart_required keys from the save response until the next save", async () => {
    updateSettings.mockResolvedValueOnce({
      ...SETTINGS,
      restart_required: ["sync_run_retention_days", "retention_batch_size"],
    });
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.values?.app_url).toBe("https://ampy3.example.com"));

    await act(async () => {
      await result.current.save(() => ({ sync_run_retention_days: 90 }));
    });
    expect(result.current.restartRequired).toEqual([
      "sync_run_retention_days",
      "retention_batch_size",
    ]);

    updateSettings.mockResolvedValueOnce({ ...SETTINGS, restart_required: [] });
    await act(async () => {
      await result.current.save(() => ({ app_url: "https://ampy3.example.com" }));
    });
    expect(result.current.restartRequired).toEqual([]);
  });

  it("maps ApiError fieldErrors and clears a field error when that field changes", async () => {
    updateSettings.mockRejectedValueOnce(
      makeApiError("oidc_issuer_url: must be an absolute http(s) URL", 422, {
        oidc_issuer_url: "OIDC Issuer URL must be an absolute http(s) URL",
      }),
    );
    const { result } = renderHook(
      () =>
        useSettingsForm({
          pick: (data) => ({ app_url: data.app_url, oidc_issuer_url: "" }),
        }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.values?.app_url).toBe("https://ampy3.example.com"));

    await act(async () => {
      const saved = await result.current.save(() => ({ oidc_issuer_url: "bad" }));
      expect(saved).toBe(false);
    });
    expect(result.current.fieldErrors.oidc_issuer_url).toBe(
      "OIDC Issuer URL must be an absolute http(s) URL",
    );
    expect(result.current.error).toContain("must be an absolute http(s) URL");

    act(() => result.current.setField("oidc_issuer_url", "https://issuer.example.test"));
    expect(result.current.fieldErrors.oidc_issuer_url).toBeUndefined();

    updateSettings.mockResolvedValueOnce(SETTINGS);
    await act(async () => {
      await result.current.save(() => ({ oidc_issuer_url: "https://issuer.example.test" }));
    });
    expect(result.current.fieldErrors).toEqual({});
  });

  it("tracks dirty state from the loaded baseline and resets to it", async () => {
    const { result } = renderHook(
      () =>
        useSettingsForm({
          pick: (data) => ({
            app_url: data.app_url,
            trusted_proxies: data.trusted_proxies ?? [],
          }),
        }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.values?.app_url).toBe("https://ampy3.example.com"));
    expect(result.current.isDirty).toBe(false);

    act(() => result.current.setField("app_url", "https://changed.example.com"));
    expect(result.current.isDirty).toBe(true);

    act(() => result.current.reset());
    expect(result.current.values?.app_url).toBe("https://ampy3.example.com");
    expect(result.current.isDirty).toBe(false);

    // Array values compare by content, not reference.
    act(() => result.current.setField("trusted_proxies", []));
    expect(result.current.isDirty).toBe(false);
    act(() => result.current.setField("trusted_proxies", ["10.0.0.0/8"]));
    expect(result.current.isDirty).toBe(true);
    act(() => result.current.reset());
    expect(result.current.values?.trusted_proxies).toEqual([]);
    expect(result.current.isDirty).toBe(false);
  });

  it("updates the baseline after a successful save and clears a field error on edit", async () => {
    updateSettings.mockRejectedValueOnce(
      makeApiError("app_url: bad", 422, { app_url: "App URL must be an absolute http(s) URL" }),
    );
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.values?.app_url).toBe("https://ampy3.example.com"));

    await act(async () => {
      await result.current.save(() => ({ app_url: "bad" }));
    });
    expect(result.current.fieldErrors.app_url).toBe("App URL must be an absolute http(s) URL");
    expect(result.current.error).toContain("bad");
    expect(result.current.isDirty).toBe(false);

    act(() => result.current.clearFieldError("app_url"));
    expect(result.current.fieldErrors.app_url).toBeUndefined();
    expect(result.current.error).toBeNull();

    act(() => result.current.setField("app_url", "https://new.example.com"));
    expect(result.current.isDirty).toBe(true);
    updateSettings.mockResolvedValueOnce({ ...SETTINGS, app_url: "https://new.example.com" });
    await act(async () => {
      await result.current.save((values) => ({ app_url: String(values.app_url) }));
    });
    expect(result.current.values?.app_url).toBe("https://new.example.com");
    expect(result.current.isDirty).toBe(false);
  });

  it("clears a save error when a retry save succeeds", async () => {
    updateSettings.mockRejectedValueOnce(new Error("backend down"));
    const { result } = renderHook(
      () => useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
      { wrapper: freshWrapper() },
    );
    await waitFor(() => expect(result.current.values?.app_url).toBe("https://ampy3.example.com"));

    let saved = false;
    await act(async () => {
      saved = await result.current.save(() => ({ app_url: "x" }));
    });
    expect(saved).toBe(false);
    expect(result.current.error).toContain("backend down");

    updateSettings.mockResolvedValue(SETTINGS);
    await act(async () => {
      saved = await result.current.save(() => ({ app_url: "https://ampy3.example.com" }));
    });
    expect(saved).toBe(true);
    expect(result.current.error).toBeNull();
  });
});
