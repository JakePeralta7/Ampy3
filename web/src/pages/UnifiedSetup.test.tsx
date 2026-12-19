import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { QUERY_KEYS } from "../api/query-keys";
import { settingsAPI } from "../api/settings";
import { makeApiError } from "../test/apiError";
import { UnifiedSetupPage } from "./UnifiedSetup";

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

const getSettingsProbe = vi.mocked(settingsAPI.getSettingsProbe);
const setup = vi.mocked(settingsAPI.setup);
const getPlexResources = vi.mocked(settingsAPI.getPlexResources);
const setupPlexTarget = vi.mocked(settingsAPI.setupPlexTarget);
const updateSettings = vi.mocked(settingsAPI.updateSettings);
const listTargets = vi.mocked(settingsAPI.listTargets);

// Factory-metadata projection for the two shipped targets, as served by
// GET /v1/targets/ — the manual setup form is built from this payload.
const TARGET_INFOS = [
  {
    id: "Plex",
    name: "Plex",
    display_name: "Plex Media Server",
    required_keys: ["plex_host", "plex_token"],
    sensitive_keys: ["plex_token"],
    config_fields: [
      {
        key: "plex_host",
        label: "Host URL",
        type: "text",
        placeholder: "http://plex.lan:32400",
        hint: "",
        sensitive: false,
        required: true,
      },
      {
        key: "plex_token",
        label: "Token",
        type: "password",
        placeholder: "Plex API token",
        hint: "Find your token at plex.tv/api/v2/user",
        sensitive: true,
        required: true,
      },
    ],
  },
  {
    id: "Jellyfin",
    name: "Jellyfin",
    display_name: "Jellyfin",
    required_keys: ["jellyfin_server_url", "jellyfin_api_key", "jellyfin_user_id"],
    sensitive_keys: ["jellyfin_api_key"],
    config_fields: [
      {
        key: "jellyfin_server_url",
        label: "Server URL",
        type: "url",
        placeholder: "http://jellyfin.lan:8096",
        hint: "",
        sensitive: false,
        required: true,
      },
      {
        key: "jellyfin_api_key",
        label: "API Key",
        type: "password",
        placeholder: "API key or access token",
        hint: "",
        sensitive: true,
        required: true,
      },
      {
        key: "jellyfin_user_id",
        label: "User ID",
        type: "text",
        placeholder: "Jellyfin user ID",
        hint: "Leave empty to use the API key's associated user",
        sensitive: false,
        required: false,
      },
    ],
  },
];

const SECRET_KEY = "s".repeat(32);

function renderSetup(path = "/setup") {
  return render(
    <QueryClientProvider client={clientHolder.current}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/setup" element={<UnifiedSetupPage />} />
          <Route path="/" element={<div>dashboard-home</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function errorSummary(): HTMLElement {
  // Field errors are also role="alert" paragraphs, so target the summary
  // container via its heading instead of an accessible-name query.
  return screen.getByText(/Please fix the following/).closest("div[tabindex='-1']") as HTMLElement;
}

function fillSystemStep(token = "setup-token-value", secretKey = SECRET_KEY) {
  fireEvent.change(screen.getByLabelText(/setup token/i), { target: { value: token } });
  fireEvent.change(screen.getByLabelText(/secret key/i), { target: { value: secretKey } });
}

describe("UnifiedSetupPage (shared first-run shell)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clientHolder.current = createTestClient();
    document.title = "Ampy3";
    // Fresh install: the settings probe rejects, so the wizard stays put.
    getSettingsProbe.mockRejectedValue(new Error("not set up"));
    setup.mockResolvedValue({ success: true, message: "configured" });
    getPlexResources.mockResolvedValue({ servers: [] });
    setupPlexTarget.mockResolvedValue(undefined as never);
    updateSettings.mockResolvedValue({ secret_key_set: true } as never);
    listTargets.mockResolvedValue(TARGET_INFOS as never);
  });

  it("renders the system step on FirstRunShell with wizard indicator semantics", () => {
    renderSetup();

    expect(screen.getByRole("heading", { level: 1, name: "Welcome to Ampy3" })).toBeInTheDocument();
    expect(screen.getByText("Step 1 of 3")).toBeInTheDocument();

    const nav = screen.getByRole("navigation", { name: "Setup steps" });
    const items = within(nav).getAllByRole("listitem");
    expect(items[0]).toHaveAttribute("aria-current", "step");
    expect(items[0]).toHaveTextContent("System settings");
    expect(items[1]).not.toHaveAttribute("aria-current");
    // The indicator is status-only, never clickable.
    expect(within(nav).queryByRole("button")).not.toBeInTheDocument();
    expect(within(nav).queryByRole("link")).not.toBeInTheDocument();

    expect(screen.queryByRole("button", { name: "Back" })).not.toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Configure your system settings" }),
    ).toBeInTheDocument();

    // Token help names the log source and the restart recovery (AT1).
    expect(screen.getByText(/one-time token from the server log/i)).toBeInTheDocument();
    expect(screen.getByText(/docker compose logs/)).toBeInTheDocument();
    expect(screen.getByText(/restart Ampy3 to mint a new one/)).toBeInTheDocument();
    expect(screen.queryByText(/AMPY3_SETUP_TOKEN/)).not.toBeInTheDocument();
  });

  it("validates on Save and continue: summary gets focus, title is prefixed, values preserved", async () => {
    renderSetup();

    const tokenInput = screen.getByLabelText(/setup token/i);
    fireEvent.change(tokenInput, { target: { value: "tok123" } });
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    expect(setup).not.toHaveBeenCalled();
    // RHF validation is async (zod resolver), so the errors land after
    // the click settles rather than synchronously as they did when the
    // validation was hand-rolled.
    await waitFor(() =>
      expect(screen.getAllByText("Secret key is required").length).toBeGreaterThan(0),
    );

    const summary = errorSummary();
    await waitFor(() => expect(summary).toHaveFocus());
    expect(document.title).toBe("Error: Set up Ampy3");

    // The entered token value survives the failed submit.
    expect(tokenInput).toHaveValue("tok123");
  });

  it("clears a field error when the field changes, keeping the others", async () => {
    renderSetup();

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await waitFor(() =>
      expect(screen.getAllByText(/setup token is required/i).length).toBeGreaterThan(0),
    );
    await waitFor(() =>
      expect(screen.getAllByText("Secret key is required").length).toBeGreaterThan(0),
    );

    fireEvent.change(screen.getByLabelText(/setup token/i), { target: { value: "tok" } });

    await waitFor(() => expect(screen.queryAllByText(/setup token is required/i)).toHaveLength(0));
    await waitFor(() =>
      expect(screen.getAllByText("Secret key is required").length).toBeGreaterThan(0),
    );
  });

  it("submits the setup token in the request body and advances with heading focus", async () => {
    renderSetup();
    // Let the mount probe settle first (an in-flight probe would dedup
    // the completion invalidation onto itself instead of refetching).
    await waitFor(() =>
      expect(clientHolder.current.getQueryState(QUERY_KEYS.settingsProbe)?.fetchStatus).toBe(
        "idle",
      ),
    );
    fillSystemStep();

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    await waitFor(() =>
      expect(setup).toHaveBeenCalledWith({
        secret_key: SECRET_KEY,
        require_auth: false,
        setup_token: "setup-token-value",
      }),
    );
    // Setup completion invalidates the probes: the probe refetches.
    await waitFor(() => expect(getSettingsProbe.mock.calls.length).toBeGreaterThanOrEqual(2));

    const targetHeading = await screen.findByRole("heading", { name: "Set up your sync target" });
    await waitFor(() => expect(targetHeading).toHaveFocus());
    expect(screen.getByText("Step 2 of 3")).toBeInTheDocument();

    // No target chosen yet: Continue is disabled (not busy).
    const primary = screen.getByRole("button", { name: "Continue" });
    expect(primary).toBeDisabled();
    expect(primary).not.toHaveAttribute("aria-busy");
    expect(screen.getByText("Plex")).toBeInTheDocument();
    expect(screen.getByText("Jellyfin")).toBeInTheDocument();
  });

  it("surfaces the preserved 401 on the token field with restart recovery copy", async () => {
    setup.mockRejectedValueOnce(makeApiError("unauthenticated", 401));
    renderSetup();
    fillSystemStep("wrong-token");

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    // The message appears both in the summary link and the field error.
    expect(
      (await screen.findAllByText(/restart Ampy3 to mint a new one\./)).length,
    ).toBeGreaterThan(0);
    expect(screen.getAllByText(/docker compose logs/).length).toBeGreaterThan(0);
    // Still on the system step.
    expect(
      screen.getByRole("heading", { name: "Configure your system settings" }),
    ).toBeInTheDocument();
    const summary = errorSummary();
    await waitFor(() => expect(summary).toHaveFocus());
  });

  it("auth mode: Continue stays disabled until a server is selected, then completes via the panel CTA", async () => {
    // OAuth return: probe reports configured + require_auth, ?step=target.
    // Only the mount probe resolves configured; later probes (step changes)
    // reject so the probe's complete-step redirect does not pre-empt the
    // completion panel under test.
    getSettingsProbe.mockReset();
    getSettingsProbe.mockResolvedValueOnce({ secret_key_set: true, require_auth: true } as never);
    getSettingsProbe.mockRejectedValue(new Error("not set up"));
    getPlexResources.mockResolvedValue({
      servers: [
        {
          name: "Living Room Plex",
          client_identifier: "client-123",
          owned: true,
          product: "Plex Media Server",
          product_version: "1.40.0",
          connections: [
            { uri: "http://192.168.1.100:32400", local: true, relay: false, status: 200 },
          ],
        },
      ],
    });

    renderSetup("/setup?step=target");

    expect(await screen.findByText("Living Room Plex")).toBeInTheDocument();
    const primary = screen.getByRole("button", { name: "Continue" });
    expect(primary).toBeDisabled();
    expect(primary).not.toHaveAttribute("aria-busy");

    fireEvent.click(screen.getByRole("button", { name: /192\.168\.1\.100:32400/ }));
    expect(primary).toBeEnabled();
    expect(primary).not.toHaveAttribute("aria-busy");

    fireEvent.click(primary);
    await waitFor(() =>
      expect(setupPlexTarget).toHaveBeenCalledWith("http://192.168.1.100:32400", "client-123"),
    );

    const completionHeading = await screen.findByRole("heading", { name: "Setup complete!" });
    await waitFor(() => expect(completionHeading).toHaveFocus());

    fireEvent.click(screen.getByRole("button", { name: "Open Ampy3" }));
    expect(await screen.findByText("dashboard-home")).toBeInTheDocument();
  });

  it("manual mode: a failed mount targets read is retried on entering the target step", async () => {
    listTargets.mockReset();
    listTargets.mockRejectedValueOnce(new Error("not set up"));
    listTargets.mockResolvedValue(TARGET_INFOS as never);

    renderSetup();
    fillSystemStep();
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    expect(await screen.findByText("Jellyfin")).toBeInTheDocument();
    expect(listTargets.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it("manual Jellyfin: back to selection, field validation on Continue, then completion", async () => {
    renderSetup();
    fillSystemStep();
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await screen.findByRole("heading", { name: "Set up your sync target" });

    fireEvent.click(screen.getByText("Jellyfin"));
    // Back to the target-type chooser, then pick Jellyfin again.
    fireEvent.click(screen.getByRole("button", { name: /back to target selection/i }));
    expect(screen.queryByLabelText(/server url/i)).not.toBeInTheDocument();
    fireEvent.click(screen.getByText("Jellyfin"));

    const primary = screen.getByRole("button", { name: "Continue" });
    expect(primary).toBeEnabled();
    fireEvent.click(primary);

    expect(updateSettings).not.toHaveBeenCalled();
    expect(screen.getAllByText("Server URL is required").length).toBeGreaterThan(0);
    expect(screen.getAllByText("API Key is required").length).toBeGreaterThan(0);
    const summary = errorSummary();
    await waitFor(() => expect(summary).toHaveFocus());

    fireEvent.change(screen.getByLabelText(/server url/i), {
      target: { value: "http://192.168.1.100:8096" },
    });
    fireEvent.change(screen.getByLabelText(/api key/i), {
      target: { value: "jellyfin-key" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        jellyfin_server_url: "http://192.168.1.100:8096",
        jellyfin_api_key: "jellyfin-key",
        jellyfin_user_id: "",
      }),
    );
    // Manual completion primes both probe caches from the saved settings.
    expect(clientHolder.current.getQueryData(QUERY_KEYS.settingsProbe)).toMatchObject({
      secret_key_set: true,
    });
    expect(clientHolder.current.getQueryData(QUERY_KEYS.setupStatus)).toMatchObject({
      secret_key_set: true,
    });

    await screen.findByRole("heading", { name: "Setup complete!" });
    fireEvent.click(screen.getByRole("button", { name: "Open Ampy3" }));
    expect(await screen.findByText("dashboard-home")).toBeInTheDocument();
  });

  it("manual Plex completion auto-redirects to the dashboard after the finished state", async () => {
    renderSetup();
    fillSystemStep();
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await screen.findByRole("heading", { name: "Set up your sync target" });

    fireEvent.click(screen.getByText("Plex"));
    fireEvent.change(screen.getByLabelText(/host url/i), {
      target: { value: "192.168.1.100:32400" },
    });
    fireEvent.change(screen.getByLabelText(/token/i), {
      target: { value: "plex-token-value" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    await waitFor(() =>
      expect(updateSettings).toHaveBeenCalledWith({
        plex_host: "192.168.1.100:32400",
        plex_token: "plex-token-value",
      }),
    );
    await screen.findByRole("heading", { name: "Setup complete!" });

    // Preserved behaviour: the finished state redirects on its own.
    expect(
      await screen.findByText("dashboard-home", undefined, { timeout: 4000 }),
    ).toBeInTheDocument();
  });

  it("RHF wiring: failed submit sets aria-invalid/describedby to the field error; summary links focus the field", async () => {
    renderSetup();

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    const tokenInput = screen.getByLabelText(/setup token/i);
    const secretInput = screen.getByLabelText(/secret key/i);
    await waitFor(() => expect(tokenInput).toHaveAttribute("aria-invalid", "true"));
    expect(tokenInput).toHaveAttribute("aria-describedby", "setup-token-error");
    expect(document.getElementById("setup-token-error")).toHaveTextContent(
      "Setup token is required (see docker compose logs)",
    );
    await waitFor(() => expect(secretInput).toHaveAttribute("aria-invalid", "true"));
    expect(secretInput).toHaveAttribute("aria-describedby", "secret-key-error");
    expect(document.getElementById("secret-key-error")).toHaveTextContent("Secret key is required");

    // Failed-submit focus remains the ErrorSummary (shouldFocusError:false),
    // and activating a summary link moves focus to the errored field.
    const summary = errorSummary();
    await waitFor(() => expect(summary).toHaveFocus());
    fireEvent.click(within(summary).getByRole("link", { name: /secret key is required/i }));
    await waitFor(() => expect(secretInput).toHaveFocus());
  });

  it("schema mirrors the manual rules: whitespace-only token is required, short secret gets the min-length message", async () => {
    renderSetup();

    fireEvent.change(screen.getByLabelText(/setup token/i), { target: { value: "   " } });
    fireEvent.change(screen.getByLabelText(/secret key/i), { target: { value: "short" } });
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    await waitFor(() =>
      expect(screen.getAllByText(/setup token is required/i).length).toBeGreaterThan(0),
    );
    await waitFor(() =>
      expect(
        screen.getAllByText("Secret key must be at least 32 characters").length,
      ).toBeGreaterThan(0),
    );
    expect(setup).not.toHaveBeenCalled();
    // The secret is non-empty after trim, so the required message never applies to it.
    expect(screen.queryAllByText("Secret key is required")).toHaveLength(0);
  });

  it("RHF revalidation: a still-invalid edit keeps (and updates) the error; a corrected value clears only that field", async () => {
    renderSetup();

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await waitFor(() =>
      expect(screen.getAllByText("Secret key is required").length).toBeGreaterThan(0),
    );

    // Unlike the manual clear-on-any-edit, RHF reValidateMode:"onChange"
    // re-runs the schema: "abc" is still invalid, now as too-short.
    const secretInput = screen.getByLabelText(/secret key/i);
    fireEvent.change(secretInput, { target: { value: "abc" } });
    await waitFor(() =>
      expect(
        screen.getAllByText("Secret key must be at least 32 characters").length,
      ).toBeGreaterThan(0),
    );
    expect(screen.getAllByText(/setup token is required/i).length).toBeGreaterThan(0);

    fireEvent.change(secretInput, { target: { value: SECRET_KEY } });
    await waitFor(() =>
      expect(screen.queryAllByText("Secret key must be at least 32 characters")).toHaveLength(0),
    );
    expect(screen.queryAllByText("Secret key is required")).toHaveLength(0);
    expect(screen.getAllByText(/setup token is required/i).length).toBeGreaterThan(0);
  });

  it("Generate fills a 64-char hex secret through the form store and clears its error", async () => {
    renderSetup();
    await waitFor(() =>
      expect(clientHolder.current.getQueryState(QUERY_KEYS.settingsProbe)?.fetchStatus).toBe(
        "idle",
      ),
    );

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await waitFor(() =>
      expect(screen.getAllByText("Secret key is required").length).toBeGreaterThan(0),
    );

    fireEvent.click(screen.getByRole("button", { name: "Generate" }));
    const secretInput = screen.getByLabelText(/secret key/i);
    await waitFor(() => expect((secretInput as HTMLInputElement).value).toMatch(/^[0-9a-f]{64}$/));
    await waitFor(() => expect(screen.queryAllByText("Secret key is required")).toHaveLength(0));

    fireEvent.change(screen.getByLabelText(/setup token/i), {
      target: { value: "setup-token-value" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));

    await waitFor(() =>
      expect(setup).toHaveBeenCalledWith({
        secret_key: expect.stringMatching(/^[0-9a-f]{64}$/),
        require_auth: false,
        setup_token: "setup-token-value",
      }),
    );
    await screen.findByRole("heading", { name: "Set up your sync target" });
  });

  it("409 surfaces the form-level message and a successful retry clears it and advances", async () => {
    setup.mockRejectedValueOnce(makeApiError("conflict", 409));
    renderSetup();
    await waitFor(() =>
      expect(clientHolder.current.getQueryState(QUERY_KEYS.settingsProbe)?.fetchStatus).toBe(
        "idle",
      ),
    );
    fillSystemStep();

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    expect(
      (await screen.findAllByText("Setup is already complete. Reload the page or sign in.")).length,
    ).toBeGreaterThan(0);
    expect(
      screen.getByRole("heading", { name: "Configure your system settings" }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await screen.findByRole("heading", { name: "Set up your sync target" });
    expect(setup).toHaveBeenCalledTimes(2);
    expect(
      screen.queryByText("Setup is already complete. Reload the page or sign in."),
    ).not.toBeInTheDocument();
  });

  it("401 server field error clears on correction and the successful retry re-checks the setup probes", async () => {
    setup.mockRejectedValueOnce(makeApiError("unauthenticated", 401));
    renderSetup();
    await waitFor(() =>
      expect(clientHolder.current.getQueryState(QUERY_KEYS.settingsProbe)?.fetchStatus).toBe(
        "idle",
      ),
    );
    fillSystemStep("wrong-token");

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    expect(
      (await screen.findAllByText(/restart Ampy3 to mint a new one\./)).length,
    ).toBeGreaterThan(0);

    fireEvent.change(screen.getByLabelText(/setup token/i), {
      target: { value: "correct-token" },
    });
    // The error sentence itself (unique to the 401 field error) clears on
    // revalidation; the static help paragraph also mentions restarting, so
    // it must not be the thing counted here.
    await waitFor(() =>
      expect(screen.queryAllByText(/That setup token isn't valid/)).toHaveLength(0),
    );

    const probeCallsBefore = getSettingsProbe.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await waitFor(() =>
      expect(setup).toHaveBeenLastCalledWith({
        secret_key: SECRET_KEY,
        require_auth: false,
        setup_token: "correct-token",
      }),
    );
    // Success path unchanged: invalidateSetupProbes resets the probes, so
    // CheckSetup can never act on the stale pre-setup verdict.
    await waitFor(() =>
      expect(getSettingsProbe.mock.calls.length).toBeGreaterThan(probeCallsBefore),
    );
    await screen.findByRole("heading", { name: "Set up your sync target" });
  });

  it("require_auth checkbox lives in the form values: toggling it submits require_auth:true", async () => {
    renderSetup();
    fillSystemStep();

    const checkbox = screen.getByLabelText(/require authentication/i);
    fireEvent.click(checkbox);
    await waitFor(() => expect(checkbox).toBeChecked());

    fireEvent.click(screen.getByRole("button", { name: /save and continue/i }));
    await waitFor(() =>
      expect(setup).toHaveBeenCalledWith({
        secret_key: SECRET_KEY,
        require_auth: true,
        setup_token: "setup-token-value",
      }),
    );
  });
});
