import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { HttpResponse, http } from "msw";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  IntegrationConnection,
  IntegrationOut,
  IntegrationPreviewResponse,
} from "../../../api/integrations";
import {
  LIDARR_INTEGRATION,
  makeLidarrConnection,
  makeLidarrTestResponse,
  makePreviewResponse,
} from "../../../test/integrations-api";
import { server } from "../../../test/server";
import { ConnectionCard } from "./ConnectionCard";

vi.mock("sonner", () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}));

interface PutBody {
  enabled?: boolean;
  auto_push?: boolean;
  expected_revision?: number;
  confirm_abandon?: boolean;
  config: Record<string, unknown>;
}

const CONNECTIONS_PATH = "/api/v1/integrations/lidarr/connections";
const GLOBAL_TARGET = "__global__";
const CARD_PATH = `${CONNECTIONS_PATH}/${GLOBAL_TARGET}`;
const PREVIEW_PATH = `${CARD_PATH}/preview`;
const PUSH_PATH = `${CARD_PATH}/push`;
const TEST_PATH = `${CARD_PATH}/test`;

const MBID_RADIOHEAD = "11111111-1111-4111-8111-111111111111";
const MBID_NIRVANA_UK = "22222222-2222-4222-8222-222222222222";
const MBID_NIRVANA_US = "33333333-3333-4333-8333-333333333333";
const MBID_ARTIST_X = "44444444-4444-4444-8444-444444444444";
const MBID_KNOWN = "55555555-5555-4555-8555-555555555555";

function CardHost({
  client,
  integration,
  current,
  onReload,
}: {
  client: QueryClient;
  integration: IntegrationOut;
  current: IntegrationConnection;
  onReload?: () => Promise<unknown>;
}) {
  return (
    <QueryClientProvider client={client}>
      <ConnectionCard integration={integration} connection={current} onReload={onReload} />
    </QueryClientProvider>
  );
}

function renderCard({
  integration = LIDARR_INTEGRATION,
  connection = makeLidarrConnection(),
  onReload,
}: {
  integration?: IntegrationOut;
  connection?: IntegrationConnection;
  onReload?: () => Promise<unknown>;
} = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const view = render(
    <CardHost client={client} integration={integration} current={connection} onReload={onReload} />,
  );
  return {
    ...view,
    rerenderConnection: (next: IntegrationConnection) =>
      view.rerender(
        <CardHost client={client} integration={integration} current={next} onReload={onReload} />,
      ),
  };
}

function installStatefulPut(initial: IntegrationConnection, bodies: PutBody[]) {
  let latest = initial;
  server.use(
    http.put(CARD_PATH, async ({ request }) => {
      const body = (await request.json()) as PutBody;
      bodies.push(body);
      const next: Record<string, unknown> = {
        ...latest,
        revision: latest.revision + 1,
        config: { ...(latest.config ?? {}) },
        secrets_set: { ...(latest.secrets_set ?? {}) },
      };
      const nextConfig = next.config as Record<string, unknown>;
      for (const [key, value] of Object.entries(body.config)) {
        if (key === "api_key") {
          const keySet = typeof value === "string" && value.trim() !== "";
          (next.secrets_set as Record<string, boolean>).api_key = keySet;
          continue;
        }
        if (value !== null && value !== undefined) {
          next[key] = value;
          nextConfig[key] = value;
        }
      }
      if (typeof body.enabled === "boolean") next.enabled = body.enabled;
      if (typeof body.auto_push === "boolean") next.auto_push = body.auto_push;
      latest = next as unknown as IntegrationConnection;
      return HttpResponse.json(latest);
    }),
  );
  return () => latest;
}

function readyPreview(): IntegrationPreviewResponse {
  return makePreviewResponse({
    items: [
      {
        artist_key: "artist:radiohead",
        artist_display: "Radiohead",
        track_count: 2,
        match_state: "ready",
        candidates: [
          {
            foreign_artist_id: MBID_RADIOHEAD,
            artist_name: "Radiohead",
            disambiguation: null,
            in_lidarr: false,
          },
        ],
        message: null,
      },
      {
        artist_key: "artist:nirvana",
        artist_display: "Nirvana",
        track_count: 1,
        match_state: "ambiguous",
        candidates: [
          {
            foreign_artist_id: MBID_NIRVANA_UK,
            artist_name: "Nirvana",
            disambiguation: "UK",
            in_lidarr: false,
          },
          {
            foreign_artist_id: MBID_NIRVANA_US,
            artist_name: "Nirvana",
            disambiguation: "US",
            in_lidarr: false,
          },
        ],
        message: "Multiple Lidarr artists share this name; choose one.",
      },
      {
        artist_key: "artist:artist-x",
        artist_display: "Artist X",
        track_count: 1,
        match_state: "low_confidence",
        candidates: [
          {
            foreign_artist_id: MBID_ARTIST_X,
            artist_name: "Artist Y",
            disambiguation: null,
            in_lidarr: false,
          },
        ],
        message: "Closest Lidarr match has a different name.",
      },
      {
        artist_key: "artist:nobody",
        artist_display: "Nobody",
        track_count: 1,
        match_state: "not_found",
        candidates: [],
        message: "No Lidarr match found.",
      },
      {
        artist_key: "artist:known",
        artist_display: "Known Artist",
        track_count: 3,
        match_state: "exists",
        candidates: [
          {
            foreign_artist_id: MBID_KNOWN,
            artist_name: "Known Artist",
            disambiguation: null,
            in_lidarr: true,
          },
        ],
        message: "Already in Lidarr.",
      },
    ],
    unmatched_count: 5,
    already_in_lidarr_count: 1,
    truncated: false,
  });
}

describe("Lidarr ConnectionCard", () => {
  beforeEach(() => {
    vi.mocked(toast.success).mockClear();
    vi.mocked(toast.error).mockClear();
  });

  it("renders global Lidarr metadata, options labels and last add run status", () => {
    const connection = makeLidarrConnection({
      state: "half_open",
      last_add_run: {
        run_id: 9,
        state: "done",
        counts: { added: 2, existing: 1, ambiguous: 0, skipped: 0, failed: 0 },
        skipped: {},
        error_code: null,
        error_message: null,
        created_at: null,
        updated_at: null,
      },
    });
    const { container } = renderCard({ connection });

    expect(screen.getByRole("heading", { name: "Lidarr server" })).toBeInTheDocument();
    expect(screen.getByText("One Lidarr server shared by all sync targets.")).toBeInTheDocument();
    expect(screen.getByLabelText("Lidarr URL")).toHaveValue("https://lidarr.example.test:8686");
    const apiKey = screen.getByLabelText("API key") as HTMLInputElement;
    expect(apiKey.type).toBe("password");
    expect(apiKey.value).toBe("");
    expect(apiKey.placeholder).toBe("Leave blank to keep the stored value");
    expect(apiKey).toHaveAttribute("autocomplete", "new-password");
    expect(apiKey).toHaveAttribute("spellcheck", "false");
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.getByLabelText("Root folder")).toHaveValue("/music");
    expect(screen.getByLabelText("Quality profile")).toHaveValue("2");
    expect(screen.getByLabelText("Metadata profile")).toHaveValue("3");
    expect(screen.getByLabelText("Monitor new artist albums")).toHaveValue("future");
    expect(screen.getByRole("option", { name: "Future albums only" })).toBeInTheDocument();
    expect(screen.getByLabelText("Start search for missing albums")).not.toBeChecked();
    expect(screen.getByLabelText("Allow private network")).not.toBeChecked();
    expect(screen.getByLabelText("Allow plain HTTP")).not.toBeChecked();
    expect(screen.queryByText("Auto-push after sync")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /push unmatched now/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^retry$/i })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Test connection" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Preview unmatched artists" })).toBeEnabled();
    expect(screen.getAllByText("Half-open").length).toBeGreaterThan(0);
    expect(screen.getByText("Last add run")).toBeInTheDocument();
    expect(
      screen.getByText("#9 · done · added: 2, ambiguous: 0, existing: 1, failed: 0, skipped: 0"),
    ).toBeInTheDocument();
    expect(container.textContent).not.toContain("Lidarr API key");
  });

  it("tests draft URL/key without requiring folders and auto-selects unique options", async () => {
    const posted: { config: Record<string, unknown> }[] = [];
    let putCalls = 0;
    const connection = makeLidarrConnection({
      configured: false,
      enabled: false,
      config: {
        base_url: "https://lidarr.example.test:8686",
        root_folder_path: "",
        quality_profile_id: "",
        metadata_profile_id: "",
        monitor_option: "future",
        search_for_missing_albums: false,
        allow_private_network: false,
        allow_insecure_http: false,
      },
      secrets_set: { api_key: false },
      revision: 1,
    });
    server.use(
      http.post(TEST_PATH, async ({ request }) => {
        posted.push((await request.json()) as { config: Record<string, unknown> });
        return HttpResponse.json(makeLidarrTestResponse());
      }),
      http.put(CARD_PATH, () => {
        putCalls += 1;
        return HttpResponse.json(connection);
      }),
    );
    renderCard({ connection });

    fireEvent.change(screen.getByLabelText("Lidarr URL"), {
      target: { value: "https://draft-lidarr.example.test:8686" },
    });
    fireEvent.change(screen.getByLabelText("API key"), {
      target: { value: "draft-secret-api-key" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].config).toMatchObject({
      base_url: "https://draft-lidarr.example.test:8686",
      api_key: "draft-secret-api-key",
      allow_private_network: false,
      allow_insecure_http: false,
      monitor_option: "future",
      search_for_missing_albums: false,
    });
    expect(posted[0].config).not.toHaveProperty("root_folder_path");
    expect(posted[0].config).not.toHaveProperty("quality_profile_id");
    expect(posted[0].config).not.toHaveProperty("metadata_profile_id");
    expect(putCalls).toBe(0);

    expect(
      await screen.findByText(
        "Connection test succeeded. Lidarr Home · Lidarr 3.1.6 · 1 root folder · 1 quality profile · 1 metadata profile. Draft values were tested only; nothing was saved.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Root folder")).toHaveValue("/music");
    expect(screen.getByLabelText("Root folder")).toHaveAccessibleName();
    expect(screen.getByLabelText("Quality profile")).toHaveValue("2");
    expect(screen.getByLabelText("Metadata profile")).toHaveValue("3");
    expect(screen.getAllByText(/Options loaded from the draft test/i)).toHaveLength(3);
    expect(screen.queryByRole("button", { name: /retry test/i })).not.toBeInTheDocument();
  });

  it("shows safe test failures with a retry action that reuses the draft", async () => {
    let attempt = 0;
    const posted: { config: Record<string, unknown> }[] = [];
    server.use(
      http.post(TEST_PATH, async ({ request }) => {
        attempt += 1;
        posted.push((await request.json()) as { config: Record<string, unknown> });
        if (attempt === 1) {
          return HttpResponse.json(
            makeLidarrTestResponse({
              ok: false,
              server_version: null,
              instance_name: null,
              root_folders: [],
              quality_profiles: [],
              metadata_profiles: [],
              error_code: "credential_rejected",
              error_message:
                "Lidarr rejected the API key (HTTP 401). Update the API key in Settings.",
            }),
          );
        }
        return HttpResponse.json(makeLidarrTestResponse());
      }),
    );
    renderCard({
      connection: makeLidarrConnection({
        config: { base_url: "https://draft-lidarr.example.test:8686" },
      }),
    });

    fireEvent.change(screen.getByLabelText("API key"), {
      target: { value: "draft-key-for-retry" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("Connection test failed.")).toBeInTheDocument();
    expect(screen.getByText("Error code: credential_rejected")).toBeInTheDocument();
    expect(
      screen.getByText("Lidarr rejected the API key (HTTP 401). Update the API key in Settings."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Connection test succeeded.")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Retry test" }));
    expect(
      await screen.findByText(/Connection test succeeded\. Lidarr Home · Lidarr 3\.1\.6/i),
    ).toBeInTheDocument();
    expect(posted).toHaveLength(2);
    expect(posted[1].config).toMatchObject({
      base_url: "https://draft-lidarr.example.test:8686",
      api_key: "draft-key-for-retry",
    });
  });

  it("warns on multiple returned options and requires choosing one before saving", async () => {
    const bodies: PutBody[] = [];
    const connection = makeLidarrConnection({
      config: {
        root_folder_path: "",
        quality_profile_id: "",
        metadata_profile_id: "",
      },
    });
    installStatefulPut(connection, bodies);
    server.use(
      http.post(TEST_PATH, () =>
        HttpResponse.json(
          makeLidarrTestResponse({
            root_folders: [
              { value: "/music", label: "/music", detail: "Music" },
              { value: "/music2", label: "/music2", detail: "Music 2" },
            ],
            quality_profiles: [
              { value: "2", label: "Any", detail: null },
              { value: "4", label: "Lossless", detail: null },
            ],
            metadata_profiles: [{ value: "3", label: "Standard", detail: null }],
          }),
        ),
      ),
    );
    renderCard({ connection });

    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(
      await screen.findByText("Lidarr returned 2 root folders. Choose one before saving."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Lidarr returned 2 quality profiles. Choose one before saving."),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Root folder")).toHaveValue("");
    expect(screen.getByLabelText("Quality profile")).toHaveValue("");
    // Metadata profile had exactly one option, so it was auto-selected.
    expect(screen.getByLabelText("Metadata profile")).toHaveValue("3");

    fireEvent.change(screen.getByLabelText("Root folder"), { target: { value: "/music2" } });
    fireEvent.change(screen.getByLabelText("Quality profile"), { target: { value: "4" } });
    expect(
      screen.queryByText("Lidarr returned 2 root folders. Choose one before saving."),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      auto_push: false,
      confirm_abandon: false,
      config: {
        root_folder_path: "/music2",
        quality_profile_id: "4",
        metadata_profile_id: "3",
      },
    });
    expect(bodies[0].config).not.toHaveProperty("api_key");
    await screen.findByText("Connection saved.");
  });

  it("labels a stale saved option and blocks saving until a fresh option is chosen", async () => {
    const bodies: PutBody[] = [];
    const connection = makeLidarrConnection({
      config: { root_folder_path: "/old-music" },
    });
    installStatefulPut(connection, bodies);
    server.use(
      http.post(TEST_PATH, () =>
        HttpResponse.json(
          makeLidarrTestResponse({
            root_folders: [{ value: "/new-music", label: "/new-music", detail: null }],
            quality_profiles: [
              { value: "2", label: "Any", detail: null },
              { value: "4", label: "Lossless", detail: null },
            ],
          }),
        ),
      ),
    );
    renderCard({ connection });

    expect(screen.getByLabelText("Root folder")).toHaveValue("/old-music");
    fireEvent.click(screen.getByRole("button", { name: "Test connection" }));
    expect(
      await screen.findByRole("option", { name: "Current saved value (not found in Lidarr)" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Root folder")).toHaveValue("/old-music");

    // Choosing a fresh option in another field makes the draft savable while
    // keeping the fresh test result; the stale root folder still blocks save.
    fireEvent.change(screen.getByLabelText("Quality profile"), { target: { value: "4" } });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    expect(
      await screen.findAllByText(
        "The saved value was not found on the server. Run Test connection and choose an available option.",
      ),
    ).not.toHaveLength(0);
    expect(bodies).toHaveLength(0);
    const rootSelect = screen.getByLabelText("Root folder");
    expect(rootSelect).toHaveAttribute("aria-invalid", "true");
    const summaryLink = screen.getByRole("link", {
      name: "Root folder: The saved value was not found on the server. Run Test connection and choose an available option.",
    });
    fireEvent.click(summaryLink);
    expect(rootSelect).toHaveFocus();

    fireEvent.change(rootSelect, {
      target: { value: "/new-music" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0].config).toMatchObject({
      root_folder_path: "/new-music",
      quality_profile_id: "4",
    });
  });

  it("keeps, replaces and clears the write-only API key without rendering it", async () => {
    const bodies: PutBody[] = [];
    const connection = makeLidarrConnection();
    installStatefulPut(connection, bodies);
    const { container } = renderCard({ connection });

    expect(container.textContent).not.toContain("stored-lidarr-secret");
    const apiKey = screen.getByLabelText("API key") as HTMLInputElement;
    expect(apiKey.value).toBe("");

    // Blank key keeps the stored value: change another field and save.
    fireEvent.change(screen.getByLabelText("Monitor new artist albums"), {
      target: { value: "missing" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0].config).toMatchObject({ monitor_option: "missing" });
    expect(bodies[0].config).not.toHaveProperty("api_key");
    await screen.findByText("Connection saved.");

    // Non-empty value replaces the stored key.
    fireEvent.change(apiKey, { target: { value: "replacement-lidarr-key" } });
    expect(screen.getByText("Saving will replace the stored value.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1].config.api_key).toBe("replacement-lidarr-key");
    await waitFor(() => expect(apiKey.value).toBe(""));

    // Explicit clear sends JSON null.
    fireEvent.click(screen.getByLabelText("Clear stored API key on save"));
    expect(screen.getByText("Stored value will be cleared on save.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    await waitFor(() => expect(bodies).toHaveLength(3));
    expect(bodies[2].config).toMatchObject({ api_key: null });
  });

  it("confirms a Lidarr server change and forces auto-push off", async () => {
    const bodies: PutBody[] = [];
    const connection = makeLidarrConnection({ auto_push: true });
    installStatefulPut(connection, bodies);
    renderCard({ connection });

    fireEvent.change(screen.getByLabelText("Lidarr URL"), {
      target: { value: "https://lidarr-2.example.test:8686" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    expect(await screen.findByText("Change Lidarr server?")).toBeInTheDocument();
    expect(
      screen.getByText(/retires pending artist-add runs for the previous server/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Artists already added in Lidarr are not removed/i),
    ).toBeInTheDocument();
    expect(bodies).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Change server and save" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      expected_revision: 2,
      confirm_abandon: true,
      auto_push: false,
      config: { base_url: "https://lidarr-2.example.test:8686" },
    });
    expect(
      await screen.findByText(
        "Connection saved. Pending artist-add runs for the previous Lidarr server were retired.",
      ),
    ).toBeInTheDocument();
  });

  it("disconnects with Lidarr-specific copy and a clear confirm", async () => {
    let deleteCalls = 0;
    server.use(
      http.delete(CARD_PATH, () => {
        deleteCalls += 1;
        return HttpResponse.json({ id: 1, success: true });
      }),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("Disconnect Lidarr?")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Disconnecting clears the stored API key, disables the Lidarr connection, and stops future artist adds. Artists already added in Lidarr are not removed.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect connection" }));

    await waitFor(() => expect(deleteCalls).toBe(1));
    expect(
      await screen.findByText("Connection disconnected. The stored API key was cleared."),
    ).toBeInTheDocument();
  });

  it("previews unmatched artists, requires an ambiguous choice, confirms and pushes the selection", async () => {
    const pushes: unknown[] = [];
    const preview = readyPreview();
    let releasePreview: (() => void) | undefined;
    const previewGate = new Promise<void>((resolve) => {
      releasePreview = resolve;
    });
    server.use(
      http.post(PREVIEW_PATH, async () => {
        await previewGate;
        return HttpResponse.json(preview);
      }),
      http.post(PUSH_PATH, async ({ request }) => {
        pushes.push(await request.json());
        return HttpResponse.json(
          { delivery_id: 42, correlation_id: "corr-lidarr" },
          { status: 202 },
        );
      }),
    );
    const { container } = renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(
      await screen.findByRole("status", { name: "Finding unmatched artists in Lidarr" }),
    ).toBeInTheDocument();
    releasePreview?.();
    expect(
      await screen.findByText("5 unmatched artists · 1 already in Lidarr"),
    ).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);

    expect(screen.getByText("Exact match")).toBeInTheDocument();
    expect(screen.getAllByText("Choose match").length).toBeGreaterThan(0);
    expect(screen.getByText("No exact match")).toBeInTheDocument();
    expect(screen.getByText("No match")).toBeInTheDocument();
    expect(screen.getByText("Already in Lidarr")).toBeInTheDocument();
    expect(screen.getByText("Closest Lidarr match has a different name.")).toBeInTheDocument();

    const radioheadCheckbox = screen.getByLabelText("Select Radiohead");
    const nirvanaCheckbox = screen.getByLabelText("Select Nirvana");
    const artistXCheckbox = screen.getByLabelText("Select Artist X");
    const nobodyCheckbox = screen.getByLabelText("Select Nobody");
    const knownCheckbox = screen.getByLabelText("Select Known Artist");
    expect(radioheadCheckbox).toBeEnabled();
    expect(nirvanaCheckbox).toBeDisabled();
    expect(artistXCheckbox).toBeDisabled();
    expect(nobodyCheckbox).toBeDisabled();
    expect(knownCheckbox).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add 0 selected artists to Lidarr" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Lidarr match for Nirvana"), {
      target: { value: MBID_NIRVANA_US },
    });
    expect(nirvanaCheckbox).toBeEnabled();
    fireEvent.click(radioheadCheckbox);
    fireEvent.click(nirvanaCheckbox);
    // Changing the ambiguous choice updates the already-selected MBID.
    fireEvent.change(screen.getByLabelText("Lidarr match for Nirvana"), {
      target: { value: MBID_NIRVANA_UK },
    });
    const addButton = screen.getByRole("button", { name: "Add 2 selected artists to Lidarr" });
    expect(addButton).toBeEnabled();
    fireEvent.click(addButton);

    expect(await screen.findByText("Add 2 artists to Lidarr?")).toBeInTheDocument();
    expect(
      screen.getByText(/Root folder: \/music; quality profile: #2; metadata profile: #3/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/This adds artists only\. Files are downloaded only if you enabled/i),
    ).toBeInTheDocument();
    expect(pushes).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Add artists" }));
    await waitFor(() => expect(pushes).toHaveLength(1));
    expect(pushes[0]).toEqual({
      selection: [
        { artist_key: "artist:radiohead", foreign_artist_id: MBID_RADIOHEAD },
        { artist_key: "artist:nirvana", foreign_artist_id: MBID_NIRVANA_UK },
      ],
    });
    expect(toast.success).toHaveBeenCalledWith("Queued 2 artists to add to Lidarr");
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: /selected artists to lidarr/i }),
      ).not.toBeInTheDocument(),
    );
  });

  it("renders preview empty, truncated and failure states", async () => {
    server.use(
      http.post(PREVIEW_PATH, () =>
        HttpResponse.json(
          makePreviewResponse({
            items: [
              {
                artist_key: "artist:radiohead",
                artist_display: "Radiohead",
                track_count: 2,
                match_state: "ready",
                candidates: [
                  {
                    foreign_artist_id: MBID_RADIOHEAD,
                    artist_name: "Radiohead",
                    disambiguation: null,
                    in_lidarr: false,
                  },
                ],
                message: null,
              },
            ],
            unmatched_count: 25,
            already_in_lidarr_count: 0,
            truncated: true,
          }),
        ),
      ),
    );
    const { unmount } = renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(await screen.findByText("Showing the first 20 unmatched artists.")).toBeInTheDocument();
    expect(screen.getByText("25 unmatched artists · 0 already in Lidarr")).toBeInTheDocument();
    unmount();

    server.use(
      http.post(PREVIEW_PATH, () =>
        HttpResponse.json(makePreviewResponse({ items: [], unmatched_count: 0 })),
      ),
    );
    const emptyRender = renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(
      await screen.findByText(
        "No unmatched artists found. Run a sync or review unmatched tracks first.",
      ),
    ).toBeInTheDocument();
    emptyRender.unmount();

    server.use(
      http.post(PREVIEW_PATH, () =>
        HttpResponse.json({ detail: "Lidarr is temporarily unavailable." }, { status: 503 }),
      ),
    );
    renderCard();
    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(await screen.findByText("Lidarr is temporarily unavailable.")).toBeInTheDocument();
  });

  it("shows a stale-selection push error and disables preview while dirty or disabled", async () => {
    server.use(
      http.post(PREVIEW_PATH, () => HttpResponse.json(readyPreview())),
      http.post(PUSH_PATH, () =>
        HttpResponse.json(
          {
            detail:
              "A selected artist is no longer an unmatched local artist. Refresh the preview.",
          },
          { status: 422 },
        ),
      ),
    );
    renderCard();

    // A draft edit disables preview until saved/discarded.
    fireEvent.change(screen.getByLabelText("Monitor new artist albums"), {
      target: { value: "all" },
    });
    const previewButton = screen.getByRole("button", { name: "Preview unmatched artists" });
    expect(previewButton).toBeDisabled();
    expect(previewButton).toHaveAttribute(
      "title",
      "Save and enable the connection before previewing",
    );
    fireEvent.click(screen.getByRole("button", { name: "Discard" }));
    expect(previewButton).toBeEnabled();

    fireEvent.click(previewButton);
    expect(
      await screen.findByText("5 unmatched artists · 1 already in Lidarr"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Select Radiohead"));
    fireEvent.click(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" }));
    expect(await screen.findByText("Add 1 artist to Lidarr?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Add artists" }));
    expect(
      await screen.findByText(
        "A selected artist is no longer an unmatched local artist. Refresh the preview.",
      ),
    ).toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it("disables preview selection and closes confirmation after a draft edit", async () => {
    server.use(http.post(PREVIEW_PATH, () => HttpResponse.json(readyPreview())));
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(
      await screen.findByText("5 unmatched artists · 1 already in Lidarr"),
    ).toBeInTheDocument();
    const radioheadCheckbox = screen.getByLabelText("Select Radiohead");
    expect(radioheadCheckbox).toBeEnabled();
    fireEvent.click(radioheadCheckbox);
    fireEvent.click(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" }));
    expect(await screen.findByText("Add 1 artist to Lidarr?")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Monitor new artist albums"), {
      target: { value: "all" },
    });

    expect(screen.queryByText("Add 1 artist to Lidarr?")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Select Radiohead")).toBeDisabled();
    expect(screen.getByLabelText("Lidarr match for Nirvana")).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Refresh" })).toBeDisabled();
  });

  it("clears preview results and selection after saving a changed connection", async () => {
    const bodies: PutBody[] = [];
    const connection = makeLidarrConnection({ revision: 1 });
    const latest = installStatefulPut(connection, bodies);
    server.use(http.post(PREVIEW_PATH, () => HttpResponse.json(readyPreview())));
    const { rerenderConnection } = renderCard({ connection });

    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(
      await screen.findByText("5 unmatched artists · 1 already in Lidarr"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Select Radiohead"));
    expect(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" })).toBeEnabled();

    fireEvent.change(screen.getByLabelText("Lidarr URL"), {
      target: { value: "https://lidarr-2.example.test:8686" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    expect(await screen.findByText("Change Lidarr server?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Change server and save" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    await screen.findByText(/Connection saved\./);

    rerenderConnection(latest());
    await waitFor(() =>
      expect(
        screen.queryByText("5 unmatched artists · 1 already in Lidarr"),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByLabelText("Select Radiohead")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /selected artists to lidarr/i }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preview unmatched artists" })).toBeEnabled();
  });

  it("clears preview results and selection after disconnecting", async () => {
    let deleteCalls = 0;
    server.use(
      http.delete(CARD_PATH, () => {
        deleteCalls += 1;
        return HttpResponse.json({ id: 1, success: true });
      }),
      http.post(PREVIEW_PATH, () => HttpResponse.json(readyPreview())),
    );
    const connection = makeLidarrConnection();
    const { rerenderConnection } = renderCard({ connection });

    fireEvent.click(screen.getByRole("button", { name: "Preview unmatched artists" }));
    expect(
      await screen.findByText("5 unmatched artists · 1 already in Lidarr"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText("Select Radiohead"));
    expect(screen.getByRole("button", { name: "Add 1 selected artist to Lidarr" })).toBeEnabled();

    fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    expect(await screen.findByText("Disconnect Lidarr?")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect connection" }));
    await waitFor(() => expect(deleteCalls).toBe(1));

    rerenderConnection({
      ...connection,
      enabled: false,
      state: "disconnected",
      configured: false,
      secrets_set: { api_key: false },
      revision: connection.revision + 1,
    });
    await waitFor(() =>
      expect(
        screen.queryByText("5 unmatched artists · 1 already in Lidarr"),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByLabelText("Select Radiohead")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /selected artists to lidarr/i }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Preview unmatched artists" })).toBeDisabled();
  });

  it("disables preview for a disabled connection and passes axe checks", async () => {
    const { container } = renderCard({
      connection: makeLidarrConnection({ enabled: false, state: "disabled" }),
    });
    expect(screen.getByRole("button", { name: "Preview unmatched artists" })).toBeDisabled();
    expect(screen.getAllByText("Disabled").length).toBeGreaterThan(0);
    expect(screen.queryByText("Latest delivery")).not.toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });
});
