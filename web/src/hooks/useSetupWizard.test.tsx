import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { QUERY_KEYS } from "../api/query-keys";
import { settingsAPI } from "../api/settings";
import { makeApiError } from "../test/apiError";
import { useSetupWizard } from "./useSetupWizard";

vi.mock("../api/settings", () => ({
  settingsAPI: {
    getSettingsProbe: vi.fn(),
    getSetupStatus: vi.fn(),
    setup: vi.fn(),
    getPlexResources: vi.fn(),
    setupPlexTarget: vi.fn(),
    listTargets: vi.fn(),
    updateSettings: vi.fn(),
  },
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

const getSettingsProbe = vi.mocked(settingsAPI.getSettingsProbe);
const setup = vi.mocked(settingsAPI.setup);
const getPlexResources = vi.mocked(settingsAPI.getPlexResources);
const setupPlexTarget = vi.mocked(settingsAPI.setupPlexTarget);
const updateSettings = vi.mocked(settingsAPI.updateSettings);
const listTargets = vi.mocked(settingsAPI.listTargets);

const TARGET_INFOS = [
  {
    id: "Plex",
    name: "Plex",
    display_name: "Plex Media Server",
    required_keys: ["plex_host"],
    sensitive_keys: [],
    config_fields: [
      {
        key: "plex_host",
        label: "Host URL",
        type: "text",
        placeholder: "",
        hint: "",
        sensitive: false,
        required: true,
      },
    ],
  },
  {
    id: "Jellyfin",
    name: "Jellyfin",
    display_name: "Jellyfin",
    required_keys: ["jellyfin_server_url"],
    sensitive_keys: [],
    config_fields: [
      {
        key: "jellyfin_server_url",
        label: "Server URL",
        type: "url",
        placeholder: "",
        hint: "",
        sensitive: false,
        required: true,
      },
    ],
  },
];

const SECRET_KEY = "s".repeat(32);

let client = createQueryClient();
let initialPath = "/setup";

function wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialPath]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function renderWizard() {
  return renderHook(() => useSetupWizard(), { wrapper });
}

async function submitSystem(values: { token?: string; secret?: string } = {}) {
  const { result } = renderWizard();
  await waitFor(() => expect(client.getQueryState(QUERY_KEYS.settingsProbe)).toBeDefined());
  act(() => {
    result.current.systemForm.setValue("setup_token", values.token ?? "setup-token-value");
    result.current.systemForm.setValue("secret_key", values.secret ?? SECRET_KEY);
  });
  await act(async () => {
    result.current.handleSystemConfigSubmit();
  });
  return result;
}

describe("useSetupWizard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    client = createQueryClient();
    client.setDefaultOptions({
      queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
      mutations: { retry: false },
    });
    initialPath = "/setup";
    document.title = "Ampy3";
    getSettingsProbe.mockRejectedValue(new Error("not set up"));
    setup.mockResolvedValue({ success: true, message: "configured" } as never);
    getPlexResources.mockResolvedValue({ servers: [] } as never);
    setupPlexTarget.mockResolvedValue(undefined as never);
    updateSettings.mockResolvedValue({ secret_key_set: true } as never);
    listTargets.mockResolvedValue(TARGET_INFOS as never);
  });

  it("starts on the system step with no summary errors", async () => {
    const { result } = renderWizard();
    expect(result.current.step).toBe("system");
    expect(result.current.setupComplete).toBe(false);
    expect(result.current.summaryErrors).toEqual([]);
    expect(result.current.targetContinueDisabled).toBe(true);
    await waitFor(() => expect(document.title).toBe("Set up Ampy3"));
  });

  it("stays on the system step and lists field errors when the form is invalid", async () => {
    const { result } = renderWizard();
    await act(async () => {
      result.current.handleSystemConfigSubmit();
    });
    await waitFor(() => expect(result.current.summaryErrors.length).toBeGreaterThan(0));
    expect(setup).not.toHaveBeenCalled();
    expect(result.current.step).toBe("system");
    expect(result.current.systemForm.getFieldState("setup_token").error).toBeDefined();
    expect(result.current.systemForm.getFieldState("secret_key").error).toBeDefined();
  });

  it("submits the system form and advances to the target step", async () => {
    const result = await submitSystem();
    await waitFor(() => expect(setup).toHaveBeenCalledTimes(1));
    expect(setup).toHaveBeenCalledWith({
      secret_key: SECRET_KEY,
      require_auth: false,
      setup_token: "setup-token-value",
    });
    await waitFor(() => expect(result.current.step).toBe("target"));
    expect(result.current.summaryErrors).toEqual([]);
  });

  it("resets the auth probe after auth-off setup so the local session resolves", async () => {
    client.setQueryData(QUERY_KEYS.authMe, {
      plex_user_id: "stale",
      username: "stale",
      email: null,
      thumb: null,
    });
    const result = await submitSystem();
    await waitFor(() => expect(result.current.step).toBe("target"));
    await waitFor(() => expect(client.getQueryData(QUERY_KEYS.authMe)).toBeUndefined());
  });

  it("maps a 401 onto the setup-token field and the summary", async () => {
    setup.mockRejectedValueOnce(makeApiError("unauthenticated", 401));
    const result = await submitSystem({ token: "wrong-token" });
    await waitFor(() =>
      expect(result.current.systemForm.getFieldState("setup_token").error?.message).toMatch(
        /isn't valid/,
      ),
    );
    expect(
      result.current.summaryErrors.some((item) => /isn't valid/.test(item.message ?? "")),
    ).toBe(true);
    expect(result.current.step).toBe("system");
  });

  it("maps a 409 onto a form-level summary error", async () => {
    setup.mockRejectedValueOnce(makeApiError("conflict", 409));
    const result = await submitSystem();
    await waitFor(() =>
      expect(
        result.current.summaryErrors.some(
          (item) => item.message === "Setup is already complete. Reload the page or sign in.",
        ),
      ).toBe(true),
    );
  });

  it("generates a 64-character hex secret key and clears its error", async () => {
    const { result } = renderWizard();
    act(() => {
      result.current.systemForm.setValue("secret_key", "short");
    });
    await act(async () => {
      result.current.handleSystemConfigSubmit();
    });
    await waitFor(() =>
      expect(result.current.systemForm.getFieldState("secret_key").error).toBeDefined(),
    );

    act(() => result.current.generateSecretKey());
    expect(result.current.systemForm.getValues("secret_key")).toMatch(/^[0-9a-f]{64}$/);
    await waitFor(() =>
      expect(result.current.systemForm.getFieldState("secret_key").error).toBeUndefined(),
    );
  });

  it("moves to the target step from the OAuth callback query", async () => {
    initialPath = "/setup?step=target";
    const { result } = renderWizard();
    await waitFor(() => expect(result.current.step).toBe("target"));
  });

  it("marks setup complete when the probe reports a configured install", async () => {
    getSettingsProbe.mockReset();
    getSettingsProbe.mockResolvedValue({ secret_key_set: true, require_auth: false } as never);
    const { result } = renderWizard();
    await waitFor(() => expect(result.current.setupComplete).toBe(true));
  });

  it("validates manual target fields and completes through updateSettings", async () => {
    initialPath = "/setup?step=target";
    const { result } = renderWizard();
    await waitFor(() => expect(result.current.step).toBe("target"));
    await waitFor(() => expect(result.current.targetInfos.length).toBe(2));

    act(() => result.current.selectManualTarget("Jellyfin"));
    expect(result.current.manualMode).toBe(true);
    await act(async () => {
      await result.current.handleTargetSetup();
    });
    expect(result.current.targetErrors.jellyfin_server_url).toBe("Server URL is required");
    expect(updateSettings).not.toHaveBeenCalled();

    act(() => result.current.handleManualConfigChange("jellyfin_server_url", "http://jf.lan"));
    expect(result.current.targetErrors.jellyfin_server_url).toBe("");

    const timeoutSpy = vi.spyOn(window, "setTimeout").mockImplementation((() => 0) as never);
    await act(async () => {
      await result.current.handleTargetSetup();
    });
    expect(updateSettings).toHaveBeenCalledWith({
      jellyfin_server_url: "http://jf.lan",
    });
    expect(result.current.step).toBe("complete");
    timeoutSpy.mockRestore();
  });

  it("auth mode: selects a discovered server and calls setupPlexTarget", async () => {
    initialPath = "/setup?step=target";
    getSettingsProbe.mockReset();
    getSettingsProbe.mockResolvedValueOnce({ secret_key_set: true, require_auth: true } as never);
    getSettingsProbe.mockRejectedValue(new Error("not set up"));
    getPlexResources.mockResolvedValue({
      servers: [
        {
          name: "Living Room Plex",
          client_identifier: "client-123",
          owned: true,
          connections: [{ uri: "http://192.168.1.100:32400", local: true }],
        },
      ],
    } as never);

    const { result } = renderWizard();
    await waitFor(() => expect(result.current.requireAuth).toBe(true));
    await waitFor(() => expect(result.current.servers.length).toBe(1));
    expect(result.current.targetContinueDisabled).toBe(true);

    act(() => result.current.setSelectedTarget({ serverIdx: 0, connIdx: 0 }));
    expect(result.current.targetContinueDisabled).toBe(false);
    const timeoutSpy = vi.spyOn(window, "setTimeout").mockImplementation((() => 0) as never);
    await act(async () => {
      await result.current.handleTargetSetup();
    });
    expect(setupPlexTarget).toHaveBeenCalledWith("http://192.168.1.100:32400", "client-123");
    expect(result.current.step).toBe("complete");
    timeoutSpy.mockRestore();
  });
});
