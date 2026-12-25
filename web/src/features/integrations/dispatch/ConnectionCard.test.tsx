import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { HttpResponse, http } from "msw";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { IntegrationConnection, IntegrationOut } from "../../../api/integrations";
import {
  DISPATCH_INTEGRATION,
  makeConnection,
  makeManagedTask,
  makeTestResponse,
} from "../../../test/integrations-api";
import { server } from "../../../test/server";
import { ConnectionCard } from "./ConnectionCard";

interface PutBody {
  enabled?: boolean;
  auto_push?: boolean;
  expected_revision?: number;
  confirm_abandon?: boolean;
  config: Record<string, unknown>;
}

const CONNECTIONS_PATH = "/api/v1/integrations/dispatch/connections";
const TASKS_PATH = `${CONNECTIONS_PATH}/Plex/tasks`;

function renderCard({
  integration = DISPATCH_INTEGRATION,
  connection = makeConnection(),
  onReload,
}: {
  integration?: IntegrationOut;
  connection?: IntegrationConnection;
  onReload?: () => Promise<unknown>;
} = {}) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ConnectionCard integration={integration} connection={connection} onReload={onReload} />
    </QueryClientProvider>,
  );
}

function installStatefulPut(initial: IntegrationConnection, bodies: PutBody[]) {
  let latest = initial;
  server.use(
    http.put(`${CONNECTIONS_PATH}/Plex`, async ({ request }) => {
      const body = (await request.json()) as PutBody;
      bodies.push(body);
      const next: Record<string, unknown> = {
        ...latest,
        revision: latest.revision + 1,
        config: { ...(latest.config ?? {}) },
      };
      const nextConfig = next.config as Record<string, unknown>;
      for (const [key, value] of Object.entries(body.config)) {
        if (key === "token") {
          const tokenSet = typeof value === "string" && value.trim() !== "";
          next.token_set = tokenSet;
          next.secrets_set = {
            ...((next.secrets_set as Record<string, boolean> | undefined) ?? {}),
            token: tokenSet,
          };
          continue;
        }
        if (value !== null && value !== undefined) {
          next[key] = value;
          nextConfig[key] = value;
        } else {
          next[key] = null;
          delete nextConfig[key];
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

async function saveChanges() {
  fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
}

describe("ConnectionCard", () => {
  beforeEach(() => {
    server.use(http.get(TASKS_PATH, () => HttpResponse.json([])));
  });

  it("never displays the stored token and implements blank-keeps, replace, and clear-null semantics", async () => {
    const connection = makeConnection({ token: "super-secret-stored-token" });
    const bodies: PutBody[] = [];
    installStatefulPut(connection, bodies);
    const { container } = renderCard({ connection });

    expect(container.textContent).not.toContain("super-secret-stored-token");
    const tokenInput = screen.getByLabelText("API token") as HTMLInputElement;
    expect(tokenInput.type).toBe("password");
    expect(tokenInput.value).toBe("");
    expect(tokenInput.placeholder).toBe("Leave blank to keep the stored value");
    expect(screen.getByText("Configured")).toBeInTheDocument();
    expect(screen.getByText("Stored encrypted; the value is never displayed.")).toBeInTheDocument();

    // Blank keeps the stored token: change another field and save.
    fireEvent.change(screen.getByLabelText("Dispatch URL"), {
      target: { value: "https://dispatch-new.example.test" },
    });
    await saveChanges();
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      expected_revision: 3,
      enabled: true,
      auto_push: true,
      confirm_abandon: false,
      config: { base_url: "https://dispatch-new.example.test" },
    });
    expect(bodies[0].config).not.toHaveProperty("token");
    await screen.findByText("Connection saved.");

    // Non-empty replaces the stored token.
    fireEvent.change(tokenInput, { target: { value: "replacement-secret-token" } });
    expect(screen.getByText("Saving will replace the stored value.")).toBeInTheDocument();
    await saveChanges();
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1].config.token).toBe("replacement-secret-token");
    await waitFor(() => expect(tokenInput.value).toBe(""));

    // Explicit clear action sends JSON null.
    fireEvent.click(screen.getByLabelText("Clear stored API token on save"));
    expect(screen.getByText("Stored value will be cleared on save.")).toBeInTheDocument();
    await saveChanges();
    await waitFor(() => expect(bodies).toHaveLength(3));
    expect(bodies[2].config).toMatchObject({ token: null });
  });

  it("shows reload guidance on 409 settings_revision_conflict and reloads on request", async () => {
    server.use(
      http.put(`${CONNECTIONS_PATH}/Plex`, () =>
        HttpResponse.json(
          {
            detail:
              "settings_revision_conflict: this connection changed since it was loaded. Reload it and try again.",
          },
          { status: 409 },
        ),
      ),
    );
    const onReload = vi.fn(async () => {});
    renderCard({ onReload });

    const urlInput = screen.getByLabelText("Dispatch URL") as HTMLInputElement;
    fireEvent.change(urlInput, { target: { value: "https://stale.example.test" } });
    await saveChanges();

    expect(await screen.findByText(/changed since it was loaded/i)).toBeInTheDocument();
    expect(screen.getByText(/reload to get the latest revision/i)).toBeInTheDocument();
    const reloadButton = screen.getByRole("button", { name: /reload connection/i });
    fireEvent.click(reloadButton);
    await waitFor(() => expect(onReload).toHaveBeenCalledTimes(1));
    expect(urlInput.value).toBe("https://dispatch.example.test");
  });

  it("asks confirmation before a project change and sends confirm_abandon=true", async () => {
    const bodies: PutBody[] = [];
    installStatefulPut(makeConnection(), bodies);
    renderCard();

    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "34" } });
    await saveChanges();

    expect(await screen.findByText("Change Dispatch project?")).toBeInTheDocument();
    expect(
      screen.getByText(
        /abandons the managed tasks and local pointers recorded for the previous project/i,
      ),
    ).toBeInTheDocument();
    expect(bodies).toHaveLength(0);

    fireEvent.click(screen.getByRole("button", { name: "Change project and save" }));
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({
      expected_revision: 3,
      confirm_abandon: true,
      config: { project_id: 34 },
    });
    await screen.findByText(/Local managed tasks for the previous project were abandoned/i);
  });

  it("opens the abandon confirmation if the backend reports project_change_requires_confirmation", async () => {
    let call = 0;
    const bodies: PutBody[] = [];
    server.use(
      http.put(`${CONNECTIONS_PATH}/Plex`, async ({ request }) => {
        const body = (await request.json()) as PutBody;
        bodies.push(body);
        call += 1;
        if (call === 1) {
          return HttpResponse.json(
            {
              detail:
                "project_change_requires_confirmation: changing the Dispatch project abandons managed tasks in the previous project. Resend with confirm_abandon=true.",
            },
            { status: 409 },
          );
        }
        return HttpResponse.json(makeConnection({ revision: 4, project_id: 34 }));
      }),
    );
    // Start from a connection whose project id is not in the draft baseline
    // to force the backend-conflict path.
    const connection = makeConnection({ configured: false, project_id: null, revision: 0 });
    renderCard({ connection });

    fireEvent.change(screen.getByLabelText("Dispatch URL"), {
      target: { value: "https://dispatch.example.test" },
    });
    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "34" } });
    await saveChanges();

    expect(await screen.findByText("Change Dispatch project?")).toBeInTheDocument();
    expect(bodies).toHaveLength(1);
    expect(bodies[0].confirm_abandon).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Change project and save" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1].confirm_abandon).toBe(true);
  });

  it("renders threshold and subtask metadata controls with help text and saves coerced values", async () => {
    const bodies: PutBody[] = [];
    installStatefulPut(makeConnection(), bodies);
    renderCard();

    expect(
      screen.getByText("Create an artist task only when this many unique tracks are unmatched."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Consecutive unmatched runs before auto subtasks are created."),
    ).toBeInTheDocument();
    expect(screen.getByText("0 disables the cap.")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Minimum unique tracks per artist"), {
      target: { value: "3" },
    });
    fireEvent.change(screen.getByLabelText("Track subtasks"), {
      target: { value: "auto" },
    });
    fireEvent.change(screen.getByLabelText("Subtask after runs"), {
      target: { value: "4" },
    });
    fireEvent.change(screen.getByLabelText("Maximum track subtasks"), {
      target: { value: "0" },
    });

    expect(screen.getByRole("button", { name: "Discard" })).toBeEnabled();
    await saveChanges();
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0].config).toMatchObject({
      min_unique_tracks_per_artist: 3,
      track_subtask_mode: "auto",
      subtask_after_runs: 4,
      max_track_subtasks: 0,
    });
  });

  it("validates required and bounded fields before calling the API", async () => {
    const bodies: PutBody[] = [];
    installStatefulPut(makeConnection(), bodies);
    renderCard();

    fireEvent.change(screen.getByLabelText("Minimum unique tracks per artist"), {
      target: { value: "0" },
    });
    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "" } });
    await saveChanges();

    expect(await screen.findByText("Project ID is required")).toBeInTheDocument();
    expect(screen.getByText("Must be at least 1")).toBeInTheDocument();
    expect(bodies).toHaveLength(0);
  });

  it("calls push-now and retry APIs and reports their results", async () => {
    let pushCalls = 0;
    let retryCalls = 0;
    server.use(
      http.post(`${CONNECTIONS_PATH}/Plex/push`, () => {
        pushCalls += 1;
        return HttpResponse.json({ delivery_id: 55, correlation_id: "corr-push" }, { status: 202 });
      }),
      http.post(`${CONNECTIONS_PATH}/Plex/retry`, () => {
        retryCalls += 1;
        return HttpResponse.json({ reset: 2 });
      }),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: /push unmatched now/i }));
    await screen.findByText(/Manual push queued \(delivery #55\)/i);
    expect(pushCalls).toBe(1);

    fireEvent.click(screen.getByRole("button", { name: /^retry$/i }));
    await screen.findByText("Retried 2 failed deliveries.");
    expect(retryCalls).toBe(1);
  });

  it("surfaces push/retry failures", async () => {
    server.use(
      http.post(`${CONNECTIONS_PATH}/Plex/push`, () =>
        HttpResponse.json({ detail: "The connection must be enabled" }, { status: 409 }),
      ),
      http.post(`${CONNECTIONS_PATH}/Plex/retry`, () =>
        HttpResponse.json({ detail: "Retry failed upstream" }, { status: 500 }),
      ),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: /push unmatched now/i }));
    expect(await screen.findByText("The connection must be enabled")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /^retry$/i }));
    expect(await screen.findByText("Retry failed upstream")).toBeInTheDocument();
  });

  it("disables push/retry and explains next steps when the connection is disabled", () => {
    renderCard({
      connection: makeConnection({ enabled: false, state: "disabled", auto_push: false }),
    });

    expect(screen.getAllByText("Disabled").length).toBeGreaterThan(0);
    expect(
      screen.getByText(
        /The connection is disabled\. Enable it and save to resume automatic pushes\./,
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /push unmatched now/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /^retry$/i })).toBeDisabled();
    expect(screen.getByRole("button", { name: /test connection/i })).toBeEnabled();
  });

  it("surfaces state, last error, delivery summary, task counts and managed tasks", async () => {
    const connection = makeConnection({
      state: "circuit_open",
      last_error_code: "credential_rejected",
      last_error_summary: "Dispatch rejected the API token (HTTP 401).",
      last_used_at: "2026-12-17T11:00:00Z",
      managed_task_counts: { active: 2, resolved: 1 },
      last_reconcile: {
        delivery_id: 44,
        kind: "run",
        state: "dead",
        attempts: 5,
        error_code: "credential_rejected",
        created_at: "2026-12-17T10:30:00Z",
        updated_at: "2026-12-17T10:45:00Z",
      },
    });
    server.use(
      http.get(TASKS_PATH, () =>
        HttpResponse.json([
          makeManagedTask(),
          makeManagedTask({
            id: 2,
            artist_display: "Portishead",
            artist_key: "artist:portishead",
            dispatch_task_id: 902,
            state: "resolved",
          }),
        ]),
      ),
    );
    const { container } = renderCard({ connection });

    expect(screen.getAllByText("Circuit open").length).toBeGreaterThan(0);
    expect(screen.getByText("Dispatch rejected the API token (HTTP 401).")).toBeInTheDocument();
    expect(screen.getByText(/circuit breaker/i)).toBeInTheDocument();
    expect(screen.getByText("active: 2, resolved: 1")).toBeInTheDocument();
    expect(
      screen.getByText(/#44 · run · dead · 5 attempts · credential_rejected/),
    ).toBeInTheDocument();

    expect((await screen.findAllByText("Radiohead")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("Portishead").length).toBeGreaterThan(0);
    expect(screen.getByText("#9010")).toBeInTheDocument();
    expect(screen.getAllByText(/done \(#5\)/i).length).toBeGreaterThan(0);

    // Accessible control names are labelled.
    expect(screen.getByRole("switch", { name: "Enable Dispatch for Plex" })).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Auto-push Dispatch for Plex" })).toBeInTheDocument();
    expect(screen.getByLabelText("Dispatch URL")).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });

  it("shows test connection failures without persisting", async () => {
    let putCalls = 0;
    server.use(
      http.put(`${CONNECTIONS_PATH}/Plex`, () => {
        putCalls += 1;
        return HttpResponse.json(makeConnection());
      }),
      http.post(`${CONNECTIONS_PATH}/Plex/test`, () =>
        HttpResponse.json(
          makeTestResponse({
            ok: false,
            project_id: null,
            project_name: null,
            resolve_status: null,
            statuses: [],
            error_code: "credential_rejected",
            error_message: "Dispatch rejected the API token (HTTP 401).",
          }),
        ),
      ),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    expect(await screen.findByText(/Connection test failed/i)).toBeInTheDocument();
    expect(screen.getByText("Error code: credential_rejected")).toBeInTheDocument();
    expect(screen.getByText("Dispatch rejected the API token (HTTP 401).")).toBeInTheDocument();
    expect(putCalls).toBe(0);
  });

  it("saves a resolve status selected from the draft test response as a numeric config value", async () => {
    const bodies: PutBody[] = [];
    installStatefulPut(makeConnection({ resolve_status_id: 5 }), bodies);
    server.use(
      http.post(`${CONNECTIONS_PATH}/Plex/test`, () => HttpResponse.json(makeTestResponse())),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    await screen.findByRole("option", { name: "Manual (manual)" });
    fireEvent.change(screen.getByLabelText("Resolve status ID"), {
      target: { value: "9" },
    });
    await saveChanges();
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0].config).toMatchObject({ resolve_status_id: 9 });
  });

  it("explains disconnected and half-open connection states", () => {
    const { unmount } = renderCard({
      connection: makeConnection({ enabled: false, state: "disconnected", token_set: false }),
    });
    expect(screen.getByText(/disconnected and its stored secret was cleared/i)).toBeInTheDocument();
    unmount();

    renderCard({
      connection: makeConnection({
        state: "half_open",
        last_error_code: null,
        last_error_summary: null,
        last_reconcile: {
          delivery_id: 8,
          kind: "run",
          state: "dead",
          attempts: 5,
          error_code: "server_error",
          created_at: null,
          updated_at: null,
        },
      }),
    });
    expect(screen.getByText(/half-open; the next delivery probes/i)).toBeInTheDocument();
    expect(screen.getAllByText("server_error").length).toBeGreaterThan(0);
  });

  it("clears draft test results and status options when the project changes after a test", async () => {
    server.use(
      http.post(`${CONNECTIONS_PATH}/Plex/test`, () => HttpResponse.json(makeTestResponse())),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    expect(await screen.findByText(/Connection test succeeded/i)).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: "Manual (manual)" })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "34" } });

    expect(screen.queryByText(/Connection test succeeded/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Manual (manual)" })).not.toBeInTheDocument();
    expect(screen.getByText(/Run Test connection to load statuses/i)).toBeInTheDocument();
  });

  it("clears draft test results and status options on Discard after a test", async () => {
    server.use(
      http.post(`${CONNECTIONS_PATH}/Plex/test`, () => HttpResponse.json(makeTestResponse())),
    );
    renderCard();

    fireEvent.change(screen.getByLabelText("Dispatch URL"), {
      target: { value: "https://draft.example.test" },
    });
    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    expect(await screen.findByText(/Connection test succeeded/i)).toBeInTheDocument();
    expect(await screen.findByRole("option", { name: "Manual (manual)" })).toBeInTheDocument();

    const reset = screen.getByRole("button", { name: "Discard" });
    expect(reset).toBeEnabled();
    fireEvent.click(reset);

    expect(screen.getByLabelText("Dispatch URL")).toHaveValue("https://dispatch.example.test");
    expect(screen.queryByText(/Connection test succeeded/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Manual (manual)" })).not.toBeInTheDocument();
    expect(screen.getByText(/Run Test connection to load statuses/i)).toBeInTheDocument();
  });

  it("renders inline field errors and ARIA associations from the backend validation envelope", async () => {
    server.use(
      http.put(`${CONNECTIONS_PATH}/Plex`, () =>
        HttpResponse.json(
          {
            type: "about:blank",
            title: "Unprocessable Content",
            status: 422,
            detail: "Invalid integration configuration: base_url: Enter a valid URL",
            code: "validation_error",
            errors: [
              { field: "base_url", code: "invalid", detail: "Enter a valid URL" },
              {
                field: "token",
                code: "invalid",
                detail: "Enter a token to enable this connection",
              },
            ],
          },
          { status: 422 },
        ),
      ),
    );
    renderCard();

    fireEvent.change(screen.getByLabelText("Dispatch URL"), {
      target: { value: "not-a-url" },
    });
    await saveChanges();

    const urlError = await screen.findByText("Enter a valid URL");
    const tokenError = screen.getByText("Enter a token to enable this connection");
    expect(screen.getByText(/Invalid integration configuration/)).toBeInTheDocument();

    const urlInput = screen.getByLabelText("Dispatch URL");
    expect(urlInput).toHaveAttribute("aria-invalid", "true");
    expect(urlError).toHaveAttribute("id", `${urlInput.id}-error`);
    expect(urlInput.getAttribute("aria-describedby") ?? "").toContain(`${urlInput.id}-error`);

    const tokenInput = screen.getByLabelText("API token");
    expect(tokenInput).toHaveAttribute("aria-invalid", "true");
    expect(tokenError).toHaveAttribute("id", `${tokenInput.id}-error`);
    expect(tokenInput.getAttribute("aria-describedby") ?? "").toContain(`${tokenInput.id}-error`);
  });

  it("drives confirm-on-change and draft-test status options from field metadata", async () => {
    const integration: IntegrationOut = {
      ...DISPATCH_INTEGRATION,
      config_fields: [
        ...DISPATCH_INTEGRATION.config_fields.map((field) => {
          if (field.key === "project_id") return { ...field, confirm_on_change: false };
          if (field.key === "resolve_status_id") {
            return {
              ...field,
              label: "Resolve status raw",
              options_source: null,
            };
          }
          return field;
        }),
        {
          key: "workspace_id",
          label: "Workspace ID",
          type: "integer",
          secret: false,
          required: false,
          confirm_on_change: true,
          min: 0,
        },
        {
          key: "completion_stage",
          label: "Completion stage",
          type: "integer",
          secret: false,
          required: false,
          confirm_on_change: false,
          options_source: "draft_test_statuses",
          min: 0,
        },
      ],
    };
    const bodies: PutBody[] = [];
    const connection = makeConnection({
      config: { workspace_id: 4, completion_stage: 5, resolve_status_id: 5 },
    });
    installStatefulPut(connection, bodies);
    server.use(
      http.post(`${CONNECTIONS_PATH}/Plex/test`, () => HttpResponse.json(makeTestResponse())),
    );
    renderCard({ integration, connection });

    const rawStatus = screen.getByLabelText("Resolve status raw");
    expect(rawStatus.tagName).toBe("INPUT");
    expect(rawStatus).toHaveValue(5);
    const stageSelect = screen.getByLabelText("Completion stage");
    expect(stageSelect.tagName).toBe("SELECT");
    expect(stageSelect).toHaveValue("5");

    fireEvent.click(screen.getByRole("button", { name: /test connection/i }));
    expect(await screen.findByRole("option", { name: "Manual (manual)" })).toBeInTheDocument();
    fireEvent.change(stageSelect, { target: { value: "9" } });
    // Selecting a test-sourced value keeps the test result/options alive.
    expect(screen.getByText(/Connection test succeeded/i)).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "Manual (manual)" })).toBeInTheDocument();

    // project_id no longer carries confirm_on_change: save directly.
    fireEvent.change(screen.getByLabelText("Project ID"), { target: { value: "34" } });
    await saveChanges();
    await waitFor(() => expect(bodies).toHaveLength(1));
    expect(bodies[0]).toMatchObject({ confirm_abandon: false, config: { project_id: 34 } });
    expect(screen.queryByText("Change Dispatch project?")).not.toBeInTheDocument();

    // workspace_id carries confirm_on_change: confirmation is required.
    fireEvent.change(screen.getByLabelText("Workspace ID"), { target: { value: "8" } });
    await saveChanges();
    expect(await screen.findByText("Change Dispatch project?")).toBeInTheDocument();
    expect(bodies).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Change project and save" }));
    await waitFor(() => expect(bodies).toHaveLength(2));
    expect(bodies[1]).toMatchObject({
      confirm_abandon: true,
      config: { workspace_id: 8, completion_stage: 9 },
    });
  });

  it("surfaces bounded reconcile warnings, counts and skipped summaries", () => {
    renderCard({
      connection: makeConnection({
        last_reconcile: {
          delivery_id: 55,
          kind: "manual_push",
          state: "done",
          attempts: 1,
          error_code: null,
          counts: { created: 2, unchanged: 0, resolved: 1 },
          skipped: { deferred: 3, missing_artist: 0 },
          warnings: [
            "latest_run_failed",
            "warning_2",
            "warning_3",
            "warning_4",
            "warning_5",
            "warning_6",
          ],
          created_at: null,
          updated_at: null,
        },
      }),
    });

    expect(screen.getByText("Reconcile counts")).toBeInTheDocument();
    expect(screen.getByText("created: 2, resolved: 1, unchanged: 0")).toBeInTheDocument();
    expect(screen.getByText("Reconcile skipped")).toBeInTheDocument();
    expect(screen.getByText("deferred: 3, missing_artist: 0")).toBeInTheDocument();
    expect(screen.getByText("Reconcile warnings")).toBeInTheDocument();
    expect(screen.getByText("latest_run_failed")).toBeInTheDocument();
    expect(screen.getByText("warning_5")).toBeInTheDocument();
    expect(screen.queryByText("warning_6")).not.toBeInTheDocument();
  });

  it("warns that disconnect abandons local bookkeeping and calls the API on confirm", async () => {
    let deleteCalls = 0;
    server.use(
      http.delete(`${CONNECTIONS_PATH}/Plex`, () => {
        deleteCalls += 1;
        return HttpResponse.json({ id: 1, success: true });
      }),
    );
    renderCard();

    fireEvent.click(screen.getByRole("button", { name: /^disconnect$/i }));
    expect(await screen.findByText("Disconnect Plex?")).toBeInTheDocument();
    expect(screen.getByText(/abandons local managed-task pointers/i)).toBeInTheDocument();
    expect(screen.getByText(/Dispatch tasks themselves are not deleted/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Disconnect connection" }));

    await waitFor(() => expect(deleteCalls).toBe(1));
    expect(
      await screen.findByText(/Connection disconnected\. The stored secret was cleared/i),
    ).toBeInTheDocument();
  });
});
