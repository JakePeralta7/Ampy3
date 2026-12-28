import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { HttpResponse, http } from "msw";
import { MemoryRouter } from "react-router-dom";
import { toast } from "sonner";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { IntegrationConnection, IntegrationOut } from "../../../api/integrations";
import {
  LIDARR_INTEGRATION,
  makeLidarrConnection,
  makeLidarrTestResponse,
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
const TEST_PATH = `${CARD_PATH}/test`;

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
      <MemoryRouter>
        <ConnectionCard integration={integration} connection={current} onReload={onReload} />
      </MemoryRouter>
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
    expect(
      screen.queryByRole("button", { name: "Find unmatched artists" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("list", { name: "Artists missing from Lidarr" }),
    ).not.toBeInTheDocument();
    const missingArtistsLink = screen.getByRole("link", { name: "Open Missing Artists" });
    expect(missingArtistsLink).toHaveAttribute("href", "/missing-artists");
    expect(screen.getAllByText("Half-open").length).toBeGreaterThan(0);
    expect(screen.getByText("Last add run")).toBeInTheDocument();
    expect(
      screen.getByText("#9 · done · added: 2, ambiguous: 0, existing: 1, failed: 0, skipped: 0"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Enable connection turns on the Missing Artists listing and artist-add operations. Automatic Lidarr adds after sync are not available yet.",
      ),
    ).toBeInTheDocument();
    expect(container.textContent?.toLowerCase()).not.toContain("preview");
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

  it("keeps the settings card axe-clean for a disabled connection", async () => {
    const { container } = renderCard({
      connection: makeLidarrConnection({ enabled: false, state: "disabled" }),
    });
    expect(screen.getAllByText("Disabled").length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: "Open Missing Artists" })).toHaveAttribute(
      "href",
      "/missing-artists",
    );
    await expectNoSeriousAxeViolations(container);
  });
});
