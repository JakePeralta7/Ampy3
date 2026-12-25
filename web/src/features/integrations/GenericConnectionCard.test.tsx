import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it } from "vitest";

import type { IntegrationConnection, IntegrationOut } from "../../api/integrations";
import {
  GENERIC_INTEGRATION,
  makeGenericConnection,
  makeTestResponse,
} from "../../test/integrations-api";
import { server } from "../../test/server";
import { GenericConnectionCard } from "./GenericConnectionCard";

interface PutBody {
  enabled?: boolean;
  auto_push?: boolean;
  expected_revision?: number;
  confirm_abandon?: boolean;
  config: Record<string, unknown>;
}

const CONNECTIONS_PATH = "/api/v1/integrations/acme/connections";

function renderGenericCard({
  integration = GENERIC_INTEGRATION,
  connection = makeGenericConnection(),
}: {
  integration?: IntegrationOut;
  connection?: IntegrationConnection;
} = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <GenericConnectionCard integration={integration} connection={connection} />
    </QueryClientProvider>,
  );
}

describe("GenericConnectionCard", () => {
  beforeEach(() => {
    server.use(http.get(`${CONNECTIONS_PATH}/Music/tasks`, () => HttpResponse.json([])));
  });

  it("renders config_fields metadata and only declared capability operations", () => {
    const connection = makeGenericConnection({
      token: "never-render-this-secret",
      api_key_set: true,
    });
    const { container } = renderGenericCard({ connection });

    expect(screen.getByText(/Acme connection for Music/)).toBeInTheDocument();
    expect(screen.getByLabelText("Endpoint")).toHaveValue("https://acme.example");
    const region = screen.getByLabelText("Region") as HTMLSelectElement;
    expect(region.tagName).toBe("SELECT");
    expect(region.value).toBe("eu");
    expect(screen.getByRole("option", { name: "eu" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "us" })).toBeInTheDocument();

    const apiKey = screen.getByLabelText("API key") as HTMLInputElement;
    expect(apiKey.type).toBe("password");
    expect(apiKey.value).toBe("");
    expect(apiKey.placeholder).toBe("Leave blank to keep the stored value");
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(container.textContent).not.toContain("never-render-this-secret");

    // Declared capability: test_connection.
    expect(screen.getByRole("button", { name: /test connection/i })).toBeInTheDocument();
    // Undeclared capabilities: manual_push and reconcile_after_sync.
    expect(screen.queryByRole("button", { name: /push unmatched now/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^retry$/i })).not.toBeInTheDocument();
    // Disconnect follows configured state, and Dispatch-only extras are absent.
    expect(screen.getByRole("button", { name: /^disconnect$/i })).toBeInTheDocument();
    expect(screen.queryByText("Managed artist tasks")).not.toBeInTheDocument();
  });

  it("shows push and retry only when those capabilities are declared", () => {
    const integration: IntegrationOut = {
      ...GENERIC_INTEGRATION,
      capabilities: ["manual_push", "reconcile_after_sync"],
    };
    renderGenericCard({ integration });

    expect(screen.queryByRole("button", { name: /test connection/i })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /push unmatched now/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^retry$/i })).toBeInTheDocument();
  });

  it("saves metadata select/secret fields with standard connection wiring", async () => {
    const bodies: PutBody[] = [];
    server.use(
      http.put(`${CONNECTIONS_PATH}/Music`, async ({ request }) => {
        bodies.push((await request.json()) as PutBody);
        return HttpResponse.json(
          makeGenericConnection({
            revision: 4,
            config: { endpoint: "https://acme.example", region: "us", api_key: "new-secret" },
            api_key_set: true,
          }),
        );
      }),
    );
    renderGenericCard();

    fireEvent.change(screen.getByLabelText("Region"), { target: { value: "us" } });
    fireEvent.change(screen.getByLabelText("API key"), { target: { value: "new-secret" } });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      expected_revision: 3,
      enabled: true,
      auto_push: true,
      confirm_abandon: false,
      config: {
        endpoint: "https://acme.example",
        region: "us",
        api_key: "new-secret",
      },
    });
    expect(await screen.findByText("Connection saved.")).toBeInTheDocument();
  });

  it("tests draft values through the declared test_connection operation", async () => {
    const posted: { config: Record<string, unknown> }[] = [];
    server.use(
      http.post(`${CONNECTIONS_PATH}/Music/test`, async ({ request }) => {
        posted.push((await request.json()) as { config: Record<string, unknown> });
        return HttpResponse.json(makeTestResponse());
      }),
    );
    renderGenericCard();

    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0].config).toMatchObject({
      endpoint: "https://acme.example",
      region: "eu",
    });
    expect(await screen.findByText(/Connection test succeeded/i)).toBeInTheDocument();
  });
});
