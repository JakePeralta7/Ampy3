import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiGet } from "../client";
import { type AppSettings, settingsAPI } from "./index";

vi.mock("../client", () => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiPut: vi.fn(),
}));

const apiGetMock = vi.mocked(apiGet);

function settings(secretKeySet: boolean): AppSettings {
  return { secret_key_set: secretKeySet } as AppSettings;
}

describe("settingsAPI.getCachedSettings (setup probe cache)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    settingsAPI.invalidateCachedSettings();
  });

  it("serves repeated probes from one request and exposes a snapshot", async () => {
    apiGetMock.mockResolvedValue(settings(true));

    const first = await settingsAPI.getCachedSettings();
    const second = await settingsAPI.getCachedSettings();

    expect(first.secret_key_set).toBe(true);
    expect(second).toBe(first);
    expect(apiGetMock).toHaveBeenCalledTimes(1);
    expect(settingsAPI.getCachedSettingsSnapshot()?.secret_key_set).toBe(true);
  });

  it("suppresses the unauthorized redirect for the probe", async () => {
    apiGetMock.mockResolvedValue(settings(false));

    await settingsAPI.getCachedSettings();

    expect(apiGetMock).toHaveBeenCalledWith("/v1/settings/", { suppressUnauthorized: true });
  });

  it("does not cache failures, so a retry re-requests", async () => {
    apiGetMock.mockRejectedValueOnce(new Error("backend down"));
    apiGetMock.mockResolvedValueOnce(settings(true));

    await expect(settingsAPI.getCachedSettings()).rejects.toThrow("backend down");
    expect(settingsAPI.getCachedSettingsSnapshot()).toBeNull();

    await expect(settingsAPI.getCachedSettings()).resolves.toMatchObject({
      secret_key_set: true,
    });
    expect(apiGetMock).toHaveBeenCalledTimes(2);
  });

  it("refetches after invalidation and serves primed values without a request", async () => {
    apiGetMock.mockResolvedValue(settings(false));
    await settingsAPI.getCachedSettings();

    settingsAPI.invalidateCachedSettings();
    expect(settingsAPI.getCachedSettingsSnapshot()).toBeNull();

    apiGetMock.mockResolvedValue(settings(true));
    await expect(settingsAPI.getCachedSettings()).resolves.toMatchObject({
      secret_key_set: true,
    });
    expect(apiGetMock).toHaveBeenCalledTimes(2);

    settingsAPI.invalidateCachedSettings();
    settingsAPI.primeCachedSettings(settings(true));
    await expect(settingsAPI.getCachedSettings()).resolves.toMatchObject({
      secret_key_set: true,
    });
    expect(apiGetMock).toHaveBeenCalledTimes(2);
  });
});
