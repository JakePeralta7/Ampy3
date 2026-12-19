import { HttpResponse, http } from "msw";
import { describe, expect, it } from "vitest";

import { server } from "../../test/server";
import { ApiError, fieldErrorsOf } from "../client";
import { type AppSettings, settingsAPI } from "./index";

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

describe("settingsAPI (MSW)", () => {
  it("PUT sends the OIDC secret and GET/PUT responses never echo it", async () => {
    let receivedBody: Record<string, unknown> | null = null;
    server.use(
      http.put("/api/v1/settings/", async ({ request }) => {
        receivedBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...BASE_SETTINGS, restart_required: [] });
      }),
      http.get("/api/v1/settings/", () =>
        HttpResponse.json({ ...BASE_SETTINGS, restart_required: [] }),
      ),
    );

    const updated = await settingsAPI.updateSettings({
      oidc_client_secret: "fixture-oidc-secret",
      oidc_enabled: true,
    });
    expect(receivedBody).toEqual({
      oidc_client_secret: "fixture-oidc-secret",
      oidc_enabled: true,
    });
    expect(updated.oidc_client_secret_set).toBe(true);
    expect(JSON.stringify(updated)).not.toContain("fixture-oidc-secret");
    expect(updated).not.toHaveProperty("oidc_client_secret");

    const fetched = await settingsAPI.getSettings();
    expect(fetched.oidc_client_secret_set).toBe(true);
    expect(JSON.stringify(fetched)).not.toContain("fixture-oidc-secret");
    expect(fetched).not.toHaveProperty("oidc_client_secret");
  });

  it("PUT sends explicit null to clear a stored OIDC secret", async () => {
    let receivedBody: Record<string, unknown> | null = null;
    server.use(
      http.put("/api/v1/settings/", async ({ request }) => {
        receivedBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({
          ...BASE_SETTINGS,
          oidc_client_secret_set: false,
          restart_required: [],
        });
      }),
    );

    const updated = await settingsAPI.updateSettings({ oidc_client_secret: null });
    expect(receivedBody).toEqual({ oidc_client_secret: null });
    expect(updated.oidc_client_secret_set).toBe(false);
  });

  it("returns restart_required metadata from a persistence response", async () => {
    server.use(
      http.put("/api/v1/settings/", () =>
        HttpResponse.json({
          ...BASE_SETTINGS,
          restart_required: ["sync_run_retention_days"],
        }),
      ),
    );

    const updated = await settingsAPI.updateSettings({ sync_run_retention_days: 90 });
    expect(updated.restart_required).toEqual(["sync_run_retention_days"]);
  });

  it("surfaces field-keyed validation errors without echoing submitted secrets", async () => {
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
                field: "oidc_issuer_url",
                code: "value_error",
                detail: "OIDC Issuer URL must be an absolute http(s) URL",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );

    const error = await settingsAPI
      .updateSettings({ oidc_issuer_url: "not-a-url", oidc_client_secret: "secret-value" })
      .catch((err: unknown) => err);

    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(422);
    expect(fieldErrorsOf(apiError)).toEqual({
      oidc_issuer_url: "OIDC Issuer URL must be an absolute http(s) URL",
    });
    expect(JSON.stringify(fieldErrorsOf(apiError))).not.toContain("secret-value");
  });
});
