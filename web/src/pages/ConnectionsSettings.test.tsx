/// <reference types="node" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";

import type { IntegrationOut } from "../api/integrations";
import {
  createIntegrationRendererRegistry,
  type IntegrationRendererRegistry,
} from "../features/integrations/rendererRegistry";
import { routes } from "../router";
import {
  DISPATCH_INTEGRATION,
  GENERIC_INTEGRATION,
  LIDARR_INTEGRATION,
  makeConnection,
  makeGenericConnection,
  makeLidarrConnection,
  makeTestResponse,
} from "../test/integrations-api";
import { server } from "../test/server";
import { ConnectionsSettingsPage } from "./ConnectionsSettings";

interface TestBody {
  config: Record<string, unknown>;
}

function renderPage(rendererRegistry?: IntegrationRendererRegistry) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ConnectionsSettingsPage rendererRegistry={rendererRegistry} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function installDefaultHandlers(
  integration: IntegrationOut = DISPATCH_INTEGRATION,
  connection = makeConnection(),
) {
  server.use(
    http.get("/api/v1/integrations", () => HttpResponse.json([integration])),
    http.get("/api/v1/integrations/dispatch/connections", () => HttpResponse.json([connection])),
    http.get("/api/v1/integrations/dispatch/connections/Plex/tasks", () => HttpResponse.json([])),
  );
}

describe("ConnectionsSettingsPage", () => {
  beforeEach(() => {
    installDefaultHandlers();
  });

  it("registers /settings/connections as a child of /settings", () => {
    const settingsRoute = routes.find((route) => route.path === "/settings");
    expect(settingsRoute).toBeDefined();
    const child = settingsRoute?.children?.find((route) => route.path === "connections");
    expect(child).toBeDefined();
    expect(child?.element).toBeTruthy();
  });

  it("renders cards from config_fields metadata, including an added field, without displaying tokens", async () => {
    const integration: IntegrationOut = {
      ...DISPATCH_INTEGRATION,
      config_fields: [
        ...DISPATCH_INTEGRATION.config_fields,
        {
          key: "extra_note",
          label: "Extra note",
          type: "text",
          secret: false,
          required: false,
          confirm_on_change: false,
          hint: "Added by backend metadata.",
        },
      ],
    };
    installDefaultHandlers(
      integration,
      makeConnection({ token: "never-render-this-secret-token" }),
    );
    const { container } = renderPage();

    expect(await screen.findByRole("heading", { name: "Dispatch" })).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Plex" })).toBeInTheDocument();

    expect(screen.getByLabelText("Dispatch URL")).toHaveValue("https://dispatch.example.test");
    expect(screen.getByLabelText("Project ID")).toHaveValue(12);
    expect(screen.getByLabelText("Minimum unique tracks per artist")).toHaveValue(1);
    expect(screen.getByLabelText("Track subtasks")).toHaveValue("off");
    expect(screen.getByLabelText("Subtask after runs")).toHaveValue(2);
    expect(screen.getByLabelText("Maximum track subtasks")).toHaveValue(20);
    expect(screen.getByLabelText("API token")).toHaveValue("");

    // A field that exists only in metadata renders with no frontend change.
    expect(screen.getByLabelText("Extra note")).toBeInTheDocument();
    expect(screen.getByText("Added by backend metadata.")).toBeInTheDocument();

    expect(
      screen.getByText("Create an artist task only when this many unique tracks are unmatched."),
    ).toBeInTheDocument();
    expect(container.textContent).not.toContain("never-render-this-secret-token");
  });

  it("prefills added metadata fields from connection.config and preserves them typed on save", async () => {
    const integration: IntegrationOut = {
      ...DISPATCH_INTEGRATION,
      config_fields: [
        ...DISPATCH_INTEGRATION.config_fields,
        {
          key: "extra_note",
          label: "Extra note",
          type: "text",
          secret: false,
          required: false,
          confirm_on_change: false,
          hint: "Added by backend metadata.",
        },
        {
          key: "retry_budget",
          label: "Retry budget",
          type: "integer",
          secret: false,
          required: false,
          confirm_on_change: false,
          min: 1,
          max: 10,
        },
      ],
    };
    const initial = makeConnection({
      config: {
        extra_note: "stored note",
        retry_budget: 7,
        orphan_unlisted: "not in metadata",
      },
    });
    const puts: Record<string, unknown>[] = [];
    let stored = initial;
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([integration])),
      http.get("/api/v1/integrations/dispatch/connections", () => HttpResponse.json([stored])),
      http.get("/api/v1/integrations/dispatch/connections/Plex/tasks", () => HttpResponse.json([])),
      http.put("/api/v1/integrations/dispatch/connections/Plex", async ({ request }) => {
        const body = (await request.json()) as { config: Record<string, unknown> };
        puts.push(body.config);
        stored = makeConnection({
          revision: stored.revision + 1,
          config: { ...stored.config, ...body.config },
        });
        return HttpResponse.json(stored);
      }),
    );
    renderPage();

    await screen.findByRole("heading", { name: "Plex" });
    expect(screen.getByLabelText("Extra note")).toHaveValue("stored note");
    expect(screen.getByLabelText("Retry budget")).toHaveValue(7);

    fireEvent.change(screen.getByLabelText("Extra note"), {
      target: { value: "updated note" },
    });
    fireEvent.change(screen.getByLabelText("Retry budget"), { target: { value: "9" } });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(puts).toHaveLength(1));
    expect(puts[0]).toMatchObject({
      extra_note: "updated note",
      retry_budget: 9,
      base_url: "https://dispatch.example.test",
      project_id: 12,
    });
    expect(puts[0].retry_budget).toBe(9);
    expect(puts[0]).not.toHaveProperty("orphan_unlisted");
    expect(puts[0]).not.toHaveProperty("token");
    expect(await screen.findByText("Connection saved.")).toBeInTheDocument();
  });

  it("tests draft values without persisting and populates resolve-status options from the response", async () => {
    const posted: TestBody[] = [];
    let putCalls = 0;
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([DISPATCH_INTEGRATION])),
      http.get("/api/v1/integrations/dispatch/connections", () =>
        HttpResponse.json([makeConnection({ resolve_status_id: 5 })]),
      ),
      http.get("/api/v1/integrations/dispatch/connections/Plex/tasks", () => HttpResponse.json([])),
      http.post("/api/v1/integrations/dispatch/connections/Plex/test", async ({ request }) => {
        posted.push((await request.json()) as TestBody);
        return HttpResponse.json(makeTestResponse());
      }),
      http.put("/api/v1/integrations/dispatch/connections/Plex", () => {
        putCalls += 1;
        return HttpResponse.json(makeConnection());
      }),
    );
    renderPage();

    await screen.findByRole("heading", { name: "Plex" });
    const resolveSelect = screen.getByLabelText("Resolve status ID") as HTMLSelectElement;
    expect(resolveSelect.tagName).toBe("SELECT");
    expect(resolveSelect.value).toBe("5");
    expect(screen.getByText(/Run Test connection to load statuses/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Dispatch URL"), {
      target: { value: "https://draft.example.test" },
    });
    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "77" } });
    fireEvent.change(screen.getByLabelText("API token"), {
      target: { value: "draft-token-value" },
    });
    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));

    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].config).toMatchObject({
      base_url: "https://draft.example.test",
      project_id: 77,
      token: "draft-token-value",
    });
    expect(putCalls).toBe(0);

    expect(await screen.findByText(/Project: Roadmap \(#12\)/i)).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: "Done (done)" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Manual (manual)" })).toBeInTheDocument();
    expect(screen.getByText(/Statuses loaded from the draft test/i)).toBeInTheDocument();
  });

  it("renders the generic metadata card for an integration without a custom renderer", async () => {
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([GENERIC_INTEGRATION])),
      http.get("/api/v1/integrations/acme/connections", () =>
        HttpResponse.json([makeGenericConnection()]),
      ),
    );
    renderPage();

    expect(await screen.findByRole("heading", { name: "Acme" })).toBeInTheDocument();
    expect(await screen.findByLabelText("Endpoint")).toHaveValue("https://acme.example");
    expect(screen.getByLabelText("Region")).toHaveValue("eu");
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /test connection/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /push unmatched now/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^retry$/i })).not.toBeInTheDocument();
    expect(screen.queryByText("Managed tasks")).not.toBeInTheDocument();
    expect(screen.getByText(/Acme connection for Music/)).toBeInTheDocument();
  });

  it("renders the global Lidarr section as one metadata-driven card via the composition registry", async () => {
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([LIDARR_INTEGRATION])),
      http.get("/api/v1/integrations/lidarr/connections", () =>
        HttpResponse.json([makeLidarrConnection()]),
      ),
    );
    renderPage();

    expect(await screen.findByRole("heading", { name: "Lidarr" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "One Lidarr server is shared by all sync targets. Settings fields are rendered from the integration's metadata.",
      ),
    ).toBeInTheDocument();
    expect(await screen.findByRole("heading", { name: "Lidarr server" })).toBeInTheDocument();
    expect(screen.getAllByLabelText("Lidarr URL")).toHaveLength(1);
    expect(
      screen.queryByRole("button", { name: "Find unmatched artists" }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open Missing Artists" })).toHaveAttribute(
      "href",
      "/missing-artists",
    );
    expect(document.body.textContent?.toLowerCase()).not.toContain("preview");
  });

  it("renders a custom renderer supplied by the composition registry without editing the page", async () => {
    const integration: IntegrationOut = {
      ...GENERIC_INTEGRATION,
      id: "fake-integration",
      display_name: "Fake integration",
    };
    const registry = createIntegrationRendererRegistry([
      [
        "fake-integration",
        ({ integration: renderedIntegration, connection }) => (
          <div>
            Custom renderer {renderedIntegration.id}:{connection.target_id}
          </div>
        ),
      ],
    ]);
    try {
      server.use(
        http.get("/api/v1/integrations", () => HttpResponse.json([integration])),
        http.get("/api/v1/integrations/fake-integration/connections", () =>
          HttpResponse.json([
            makeGenericConnection({
              integration_id: "fake-integration",
              target_id: "Sink",
              target_name: "Sink",
            }),
          ]),
        ),
      );
      renderPage(registry);
      expect(await screen.findByText("Custom renderer fake-integration:Sink")).toBeInTheDocument();
      expect(screen.queryByLabelText("Endpoint")).not.toBeInTheDocument();
    } finally {
      server.resetHandlers();
    }
  });

  it("resolves renderers through the registry without importing Dispatch in the page", () => {
    const source = readFileSync(
      resolve(process.cwd(), "src/pages/ConnectionsSettings.tsx"),
      "utf8",
    );
    expect(source).not.toMatch(/features\/integrations\/dispatch/);
    expect(source).not.toMatch(/features\/integrations\/lidarr/);
    expect(source).toContain("integrationRendererRegistry");
    expect(source).toContain("GenericConnectionCard");
  });

  it("shows a load error with retry for the integrations list", async () => {
    let attempts = 0;
    server.use(
      http.get("/api/v1/integrations", () => {
        attempts += 1;
        if (attempts === 1) {
          return HttpResponse.json({ detail: "Integrations unavailable" }, { status: 500 });
        }
        return HttpResponse.json([DISPATCH_INTEGRATION]);
      }),
      http.get("/api/v1/integrations/dispatch/connections", () =>
        HttpResponse.json([makeConnection()]),
      ),
      http.get("/api/v1/integrations/dispatch/connections/Plex/tasks", () => HttpResponse.json([])),
    );
    renderPage();

    expect(await screen.findByText("Integrations unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByRole("heading", { name: "Dispatch" })).toBeInTheDocument();
  });

  it("shows a connection load error with retry inside the integration section", async () => {
    let attempts = 0;
    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([DISPATCH_INTEGRATION])),
      http.get("/api/v1/integrations/dispatch/connections", () => {
        attempts += 1;
        if (attempts === 1) {
          return HttpResponse.json({ detail: "Connections unavailable" }, { status: 500 });
        }
        return HttpResponse.json([makeConnection()]);
      }),
      http.get("/api/v1/integrations/dispatch/connections/Plex/tasks", () => HttpResponse.json([])),
    );
    renderPage();

    expect(await screen.findByText("Connections unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByRole("heading", { name: "Plex" })).toBeInTheDocument();
  });

  it("renders empty states when no integrations or connections are registered", async () => {
    server.use(http.get("/api/v1/integrations", () => HttpResponse.json([])));
    const { unmount } = renderPage();
    expect(await screen.findByText("No integrations are available.")).toBeInTheDocument();
    unmount();

    server.use(
      http.get("/api/v1/integrations", () => HttpResponse.json([DISPATCH_INTEGRATION])),
      http.get("/api/v1/integrations/dispatch/connections", () => HttpResponse.json([])),
    );
    renderPage();
    expect(await screen.findByText("No sync targets are registered yet.")).toBeInTheDocument();
  });
});
