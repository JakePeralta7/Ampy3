import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { HttpResponse, http } from "msw";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";

import type { AppSettings } from "../api/settings";
import { server } from "../test/server";
import { NetworkSettingsPage } from "./NetworkSettings";

const BASE_SETTINGS: AppSettings = {
  plex_host: "",
  plex_token_set: false,
  jellyfin_server_url: "",
  jellyfin_api_key_set: false,
  jellyfin_user_id: "",
  ytmusic_auth_set: false,
  yt_dlp_timeout: 300,
  ytmusic_explore_timeout_seconds: 30,
  celery_log_level: "info",
  log_format: "json",
  celery_worker_concurrency: 1,
  db_pool_timeout_seconds: 30,
  db_statement_timeout_ms: 60000,
  source_playlist_cache_ttl_seconds: 300,
  explore_cache_ttl_seconds: 900,
  session_ttl_hours: 168,
  max_bulk_operations: 100,
  history_retention_enabled: true,
  sync_run_retention_days: 365,
  audit_log_retention_days: 365,
  retention_batch_size: 500,
  behind_proxy: false,
  trusted_proxies: [],
  require_auth: true,
  app_url: "https://ampy3.example.test",
  plex_client_id: "ampy3-client",
  secret_key_set: true,
  oidc_enabled: false,
  oidc_issuer_url: "",
  oidc_client_id: "",
  oidc_client_secret_set: false,
  oidc_redirect_uri: "",
  oidc_allowed_groups: "",
  restart_required: [],
};

function renderNetwork() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/settings/network"]}>
        <ReactRouterUiProvider>
          <NetworkSettingsPage />
        </ReactRouterUiProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("NetworkSettings", () => {
  beforeEach(() => {
    document.title = "";
    server.use(http.get("/api/v1/settings/", () => HttpResponse.json(BASE_SETTINGS)));
  });

  it("renders breadcrumbs and the conditional trusted-proxies group, then saves the page scope", async () => {
    let received: Record<string, unknown> | null = null;
    let stored: AppSettings = { ...BASE_SETTINGS };
    server.use(
      http.get("/api/v1/settings/", () => HttpResponse.json(stored)),
      http.put("/api/v1/settings/", async ({ request }) => {
        received = (await request.json()) as Record<string, unknown>;
        stored = {
          ...stored,
          ...(received as Partial<AppSettings>),
          // behind_proxy/trusted_proxies are runtime keys: the real backend
          // reports no restart for them (RESTART_REQUIRED_KEYS excludes both).
          restart_required: [],
        };
        return HttpResponse.json(stored);
      }),
    );
    renderNetwork();

    expect(await screen.findByRole("link", { name: "Settings" })).toHaveAttribute(
      "href",
      "/settings",
    );
    await screen.findByRole("button", { name: /reverse proxy/i });
    expect(document.getElementById("trusted-proxies-panel")).toHaveAttribute("hidden");

    fireEvent.click(screen.getByLabelText(/behind a reverse proxy/i));
    const proxiesToggle = screen.getByRole("button", { name: /trusted proxies/i });
    expect(proxiesToggle).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("heading", { name: "Trusted proxies", level: 3 })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/trusted proxy ip ranges/i), {
      target: { value: "10.0.0.0/8\n\n192.168.0.0/16" },
    });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(received).not.toBeNull());
    expect(received).toEqual({
      behind_proxy: true,
      trusted_proxies: ["10.0.0.0/8", "192.168.0.0/16"],
    });
    expect(screen.queryByText("Restart required to apply changes")).not.toBeInTheDocument();
  });

  it("renders inside the centered md Settings column shared by the other Settings pages", async () => {
    const { container } = renderNetwork();
    await screen.findByLabelText(/behind a reverse proxy/i);
    const heading = screen.getByRole("heading", { name: "Network", level: 1 });

    // Regression guard: Network used to fall back to PageLayout's default lg
    // (max-w-7xl), pinning the header and form to the left while every other
    // Settings page used the centered md column.
    expect(container.querySelector(".max-w-7xl")).toBeNull();
    const headerColumn = heading.closest(".max-w-3xl");
    const form = container.querySelector("form");
    const contentColumn = form?.closest(".max-w-3xl");
    expect(headerColumn).toHaveClass("mx-auto");
    expect(contentColumn).toHaveClass("mx-auto");
    expect(headerColumn).not.toBe(contentColumn);
    // The form fills the shared column instead of a narrower max-w-2xl box.
    expect(form).not.toHaveClass("max-w-2xl");
  });

  it("keeps the loading skeleton in the same centered md column", () => {
    server.use(http.get("/api/v1/settings/", () => new Promise<never>(() => {})));
    const { container } = renderNetwork();

    expect(container.querySelector(".max-w-7xl")).toBeNull();
    expect(container.querySelectorAll(".max-w-3xl.mx-auto")).toHaveLength(2);
    expect(container.querySelector(".max-w-2xl")).toBeNull();
  });

  it("summarises problem+json field errors and links them to the matching control", async () => {
    server.use(
      http.put("/api/v1/settings/", () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Unprocessable Entity",
            status: 422,
            detail: "Request validation failed",
            code: "validation_error",
            errors: [
              {
                field: "trusted_proxies",
                code: "value_error",
                detail: "Trusted proxies must be valid CIDR ranges",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    renderNetwork();

    fireEvent.click(await screen.findByLabelText(/behind a reverse proxy/i));
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    const heading = await screen.findByText("Please fix the following problem");
    const summary = heading.closest('[role="alert"]') as HTMLElement;
    await waitFor(() => expect(summary).toHaveFocus());
    expect(screen.getAllByText("Trusted proxies must be valid CIDR ranges")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "Trusted proxies must be valid CIDR ranges" }),
    ).toHaveAttribute("href", "#trusted-proxies-input");
    expect(document.title).toBe("Error: Network");
  });

  it("discards the draft text and restores the baseline", async () => {
    renderNetwork();

    await screen.findByLabelText(/behind a reverse proxy/i);
    fireEvent.click(screen.getByLabelText(/behind a reverse proxy/i));
    const textarea = (await screen.findByLabelText(
      /trusted proxy ip ranges/i,
    )) as HTMLTextAreaElement;
    fireEvent.change(textarea, { target: { value: "10.0.0.0/8" } });
    const discard = screen.getByRole("button", { name: "Discard" });
    expect(discard).toBeEnabled();

    fireEvent.click(discard);

    expect(textarea).toHaveValue("");
    expect(discard).toBeDisabled();
  });

  it("has no serious axe violations", async () => {
    const { container } = renderNetwork();
    await screen.findByRole("heading", { name: "Reverse proxy" });
    await expectNoSeriousAxeViolations(container);
  });
});
