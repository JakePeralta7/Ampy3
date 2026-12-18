import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import type { IntegrationOut } from "../api/integrations";
import { routes } from "../router";
import { DISPATCH_INTEGRATION, makeConnection, makeTestResponse } from "../test/integrations-api";
import { server } from "../test/server";
import { ConnectionsSettingsPage } from "./ConnectionsSettings";

interface TestBody {
  config: Record<string, unknown>;
}

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ConnectionsSettingsPage />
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
