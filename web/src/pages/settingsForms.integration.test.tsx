import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { AppSettings } from "../api/settings";
import { server } from "../test/server";
import { InfrastructureSettingsPage } from "./InfrastructureSettings";
import { SecuritySettingsPage } from "./SecuritySettings";
import { ServerSettingsPage } from "./ServerSettings";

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
  oidc_enabled: true,
  oidc_issuer_url: "https://issuer.example.test",
  oidc_client_id: "ampy3",
  oidc_client_secret_set: true,
  oidc_redirect_uri: "https://ampy3.example.test/api/auth/oidc/callback",
  oidc_allowed_groups: "operators",
  restart_required: [],
};

function renderWithQuery(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("settings forms (real hook + MSW)", () => {
  beforeEach(() => {
    document.title = "";
    server.use(http.get("/api/v1/settings/", () => HttpResponse.json(BASE_SETTINGS)));
  });

  afterEach(() => {
    document.title = "";
  });

  it("tracks dirty state, resets to the loaded baseline, and disables Discard when clean", async () => {
    let stored: AppSettings = { ...BASE_SETTINGS };
    server.use(
      http.get("/api/v1/settings/", () => HttpResponse.json(stored)),
      http.put("/api/v1/settings/", async ({ request }) => {
        const patch = (await request.json()) as Partial<AppSettings>;
        const next = { ...stored, ...patch, restart_required: [] };
        if (typeof next.app_url === "string") {
          next.app_url = new URL(next.app_url).origin;
        }
        stored = next;
        return HttpResponse.json(next);
      }),
    );
    renderWithQuery(<ServerSettingsPage />);

    const appUrl = await screen.findByLabelText("App URL");
    const reset = screen.getByRole("button", { name: "Discard" });
    expect(appUrl).toHaveValue("https://ampy3.example.test");
    expect(reset).toBeDisabled();

    fireEvent.change(appUrl, { target: { value: "https://changed.example.test" } });
    expect(reset).toBeEnabled();

    fireEvent.click(reset);
    expect(appUrl).toHaveValue("https://ampy3.example.test");
    expect(reset).toBeDisabled();

    // Saving updates the baseline; Reset becomes disabled again.
    fireEvent.change(appUrl, { target: { value: "https://saved.example.test/" } });
    expect(reset).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    await waitFor(() => expect(appUrl).toHaveValue("https://saved.example.test"));
    await waitFor(() => expect(reset).toBeDisabled());
  });

  it("shows a focused error summary for server field errors and clears them on edit", async () => {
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
                field: "app_url",
                code: "value_error",
                detail: "App URL must be an absolute http(s) URL",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    renderWithQuery(<ServerSettingsPage />);

    const appUrl = await screen.findByLabelText("App URL");
    fireEvent.change(appUrl, { target: { value: "not-a-url" } });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    const heading = await screen.findByText("Please fix the following problem");
    const summary = heading.closest('[role="alert"]') as HTMLElement;
    await waitFor(() => expect(summary).toHaveFocus());
    expect(screen.getAllByText("App URL must be an absolute http(s) URL")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "App URL must be an absolute http(s) URL" }),
    ).toHaveAttribute("href", "#app-url");
    expect(document.title).toBe("Error: Server Settings");

    fireEvent.change(appUrl, { target: { value: "https://fixed.example.test" } });
    await waitFor(() =>
      expect(screen.queryByText("App URL must be an absolute http(s) URL")).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Please fix the following problem")).not.toBeInTheDocument();
    expect(document.title).not.toBe("Error: Server Settings");
  });

  it("clears a stale server client-secret error when typing or clearing the secret", async () => {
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
                field: "oidc_client_secret",
                code: "string_too_long",
                detail: "String should have at most 4096 characters",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    renderWithQuery(<SecuritySettingsPage />);

    const secretInput = (await screen.findByLabelText("Client Secret")) as HTMLInputElement;
    fireEvent.change(secretInput, { target: { value: "candidate-secret" } });
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    const heading = await screen.findByText("Please fix the following problem");
    await waitFor(() => expect(heading.closest('[role="alert"]')).toHaveFocus());
    expect(screen.getAllByText("String should have at most 4096 characters")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "String should have at most 4096 characters" }),
    ).toHaveAttribute("href", "#oidc-client-secret");

    fireEvent.change(secretInput, { target: { value: "replacement-secret" } });
    await waitFor(() =>
      expect(
        screen.queryByText("String should have at most 4096 characters"),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Please fix the following problem")).not.toBeInTheDocument();
    expect(document.title).not.toBe("Error: Security");
  });

  it("saves changed logging/concurrency controls and shows the API+worker restart notice", async () => {
    let stored: AppSettings = { ...BASE_SETTINGS };
    let receivedBody: Record<string, unknown> | null = null;
    server.use(
      http.get("/api/v1/settings/", () => HttpResponse.json(stored)),
      http.put("/api/v1/settings/", async ({ request }) => {
        receivedBody = (await request.json()) as Record<string, unknown>;
        stored = {
          ...stored,
          ...(receivedBody as Partial<AppSettings>),
          restart_required: ["celery_log_level", "celery_worker_concurrency"],
        };
        return HttpResponse.json(stored);
      }),
    );
    renderWithQuery(<InfrastructureSettingsPage />);

    const logLevel = await screen.findByLabelText("Log Level");
    const concurrency = screen.getByLabelText("Worker Concurrency");
    expect(logLevel).toHaveValue("info");
    expect(concurrency).toHaveValue(1);

    fireEvent.change(logLevel, { target: { value: "debug" } });
    fireEvent.change(concurrency, { target: { value: "3" } });
    expect(screen.getByRole("button", { name: "Discard" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(receivedBody).not.toBeNull());
    expect(receivedBody).toMatchObject({
      celery_log_level: "debug",
      celery_worker_concurrency: 3,
    });
    // Unchanged restart-bound keys are omitted so the server only reports
    // keys whose values actually changed.
    expect(receivedBody).not.toHaveProperty("log_format");
    expect(receivedBody).not.toHaveProperty("db_pool_timeout_seconds");
    expect(receivedBody).not.toHaveProperty("db_statement_timeout_ms");
    expect(receivedBody).not.toHaveProperty("sync_run_retention_days");

    const heading = await screen.findByText("Restart required to apply changes");
    const notice = heading.closest('[role="status"]') as HTMLElement;
    expect(notice).toHaveTextContent("Restart the API and Celery worker processes");
    expect(notice).toHaveTextContent("Log level");
    expect(notice).toHaveTextContent("Worker concurrency");
  });
});
