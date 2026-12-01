import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { settingsAPI } from "../api/settings";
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

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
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
    const { result } = renderHook(() =>
      useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
    );
    await flush();

    expect(result.current.loading).toBe(false);
    expect(result.current.values).toEqual({ app_url: "https://ampy3.example.com" });
  });

  it("saves the built payload and flashes success", async () => {
    vi.useFakeTimers();
    updateSettings.mockResolvedValue(SETTINGS);
    const { result } = renderHook(() =>
      useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
    );
    await flush();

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
    const { result } = renderHook(() =>
      useSettingsForm({ pick: (data) => ({ app_url: data.app_url }) }),
    );
    await flush();

    let saved = true;
    await act(async () => {
      saved = await result.current.save(() => ({ app_url: "x" }));
    });

    expect(saved).toBe(false);
    expect(result.current.error).toContain("backend down");
    expect(result.current.values?.app_url).toBe("https://ampy3.example.com");
  });
});
