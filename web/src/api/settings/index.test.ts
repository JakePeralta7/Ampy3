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

describe("settingsAPI.getCachedSetupStatus (public setup probe cache)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    settingsAPI.invalidateCachedSettings();
    settingsAPI.invalidateCachedSetupStatus();
  });

  it("serves repeated probes from one request to the public endpoint and exposes a snapshot", async () => {
    apiGetMock.mockResolvedValue({ secret_key_set: false });

    const first = await settingsAPI.getCachedSetupStatus();
    const second = await settingsAPI.getCachedSetupStatus();

    expect(first.secret_key_set).toBe(false);
    expect(second).toBe(first);
    expect(apiGetMock).toHaveBeenCalledTimes(1);
    expect(apiGetMock).toHaveBeenCalledWith("/v1/settings/setup-status", {
      suppressUnauthorized: true,
    });
    expect(settingsAPI.getCachedSetupStatusSnapshot()?.secret_key_set).toBe(false);
  });

  it("does not cache failures, so a retry re-requests", async () => {
    apiGetMock.mockRejectedValueOnce(new Error("backend down"));
    apiGetMock.mockResolvedValueOnce({ secret_key_set: true });

    await expect(settingsAPI.getCachedSetupStatus()).rejects.toThrow("backend down");
    expect(settingsAPI.getCachedSetupStatusSnapshot()).toBeNull();

    await expect(settingsAPI.getCachedSetupStatus()).resolves.toMatchObject({
      secret_key_set: true,
    });
    expect(apiGetMock).toHaveBeenCalledTimes(2);
  });

  it("settings invalidation and priming carry the setup-status verdict with them", async () => {
    apiGetMock.mockResolvedValue({ secret_key_set: false });
    await settingsAPI.getCachedSetupStatus();

    // Setup completion invalidates the settings cache; the stale
    // pre-setup setup-status answer must be dropped with it.
    settingsAPI.invalidateCachedSettings();
    expect(settingsAPI.getCachedSetupStatusSnapshot()).toBeNull();

    // Priming settings from a post-setup response primes the status too.
    settingsAPI.primeCachedSettings(settings(true));
    await expect(settingsAPI.getCachedSetupStatus()).resolves.toMatchObject({
      secret_key_set: true,
    });
    expect(apiGetMock).toHaveBeenCalledTimes(1);
  });
});
