import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useSettingsForm } from "../hooks/useSettingsForm";
import { InfrastructureSettingsPage } from "./InfrastructureSettings";

vi.mock("../hooks/useSettingsForm", () => ({ useSettingsForm: vi.fn() }));

const useSettingsFormMock = vi.mocked(useSettingsForm);

const BASE_SETTINGS = {
  celery_log_level: "info",
  log_format: "json",
  celery_worker_concurrency: 1,
  db_pool_timeout_seconds: 30,
  db_statement_timeout_ms: 60000,
  max_bulk_operations: 100,
  history_retention_enabled: true,
  sync_run_retention_days: 365,
  audit_log_retention_days: 365,
  retention_batch_size: 500,
  source_playlist_cache_ttl_seconds: 300,
  explore_cache_ttl_seconds: 900,
  yt_dlp_timeout: 300,
  ytmusic_explore_timeout_seconds: 30,
  session_ttl_hours: 168,
};

const BASE_VALUES = {
  source_playlist_cache_ttl_seconds: 300,
  explore_cache_ttl_seconds: 900,
  yt_dlp_timeout: 300,
  ytmusic_explore_timeout_seconds: 30,
  session_ttl_hours: 168,
  max_bulk_operations: 100,
  celery_log_level: "info",
  log_format: "json",
  celery_worker_concurrency: 1,
  db_pool_timeout_seconds: 30,
  db_statement_timeout_ms: 60000,
  history_retention_enabled: true,
  sync_run_retention_days: 365,
  audit_log_retention_days: 365,
  retention_batch_size: 500,
};

let lastPayload: Record<string, unknown> | null = null;
const saveMock = vi.fn();
const setFieldMock = vi.fn();
const resetMock = vi.fn();
const setErrorMock = vi.fn();

function setupForm({
  values = BASE_VALUES,
  settings = BASE_SETTINGS,
  fieldErrors = {},
  restartRequired = [],
  isDirty = false,
}: {
  values?: Record<string, unknown>;
  settings?: Record<string, unknown>;
  fieldErrors?: Record<string, string>;
  restartRequired?: string[];
  isDirty?: boolean;
} = {}) {
  lastPayload = null;
  saveMock.mockImplementation(async (build: (values: Record<string, unknown>) => unknown) => {
    lastPayload = build(values) as Record<string, unknown>;
    return true;
  });
  useSettingsFormMock.mockReturnValue({
    values,
    settings,
    loading: false,
    saving: false,
    error: null,
    fieldErrors,
    isDirty,
    restartRequired,
    success: false,
    setField: setFieldMock,
    reset: resetMock,
    save: saveMock,
    setError: setErrorMock,
    setSuccess: vi.fn(),
    reload: vi.fn(async () => {}),
  } as never);
}

describe("InfrastructureSettings", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupForm();
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("renders editable logging, worker concurrency, DB pool, and bulk limit controls", () => {
    render(<InfrastructureSettingsPage />);

    expect(screen.getByRole("heading", { name: "Retention" })).toBeInTheDocument();
    expect(screen.getByText("Worker restart required")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Logging" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Worker & Database" })).toBeInTheDocument();
    expect(screen.getByText("Deployment-managed Settings")).toBeInTheDocument();
    expect(screen.getByText(/CELERY_BROKER_URL/)).toBeInTheDocument();
    expect(screen.queryByText("Celery Log Level")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Log Level")).toHaveValue("info");
    expect(screen.getByLabelText("Log Format")).toHaveValue("json");
    expect(screen.getByLabelText("Worker Concurrency")).toHaveValue(1);
    expect(screen.getByLabelText("Database Pool Timeout (seconds)")).toHaveValue(30);
    expect(screen.getByLabelText("Database Statement Timeout (ms)")).toHaveValue(60000);
    expect(screen.getByLabelText("Bulk Operation Limit")).toHaveValue(100);
    expect(screen.getByLabelText("Explore Timeout")).toHaveValue(30);
  });

  it("saves only changed restart-bound keys and omits unchanged logging/worker/DB fields", async () => {
    setupForm({
      isDirty: true,
      values: {
        ...BASE_VALUES,
        sync_run_retention_days: 90,
        source_playlist_cache_ttl_seconds: 600,
      },
    });
    render(<InfrastructureSettingsPage />);

    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(saveMock).toHaveBeenCalledTimes(1));
    expect(lastPayload).not.toBeNull();
    expect(lastPayload).not.toHaveProperty("celery_log_level");
    expect(lastPayload).not.toHaveProperty("log_format");
    expect(lastPayload).not.toHaveProperty("celery_worker_concurrency");
    expect(lastPayload).not.toHaveProperty("db_pool_timeout_seconds");
    expect(lastPayload).not.toHaveProperty("db_statement_timeout_ms");
    expect(lastPayload).toMatchObject({
      source_playlist_cache_ttl_seconds: 600,
      explore_cache_ttl_seconds: 900,
      yt_dlp_timeout: 300,
      ytmusic_explore_timeout_seconds: 30,
      session_ttl_hours: 168,
      max_bulk_operations: 100,
      sync_run_retention_days: 90,
    });
    expect(lastPayload).not.toHaveProperty("history_retention_enabled");
    expect(lastPayload).not.toHaveProperty("audit_log_retention_days");
    expect(lastPayload).not.toHaveProperty("retention_batch_size");
  });

  it("sends changed logging, concurrency, and DB timeout controls", async () => {
    setupForm({
      isDirty: true,
      values: {
        ...BASE_VALUES,
        celery_log_level: "debug",
        log_format: "console",
        celery_worker_concurrency: 3,
        db_pool_timeout_seconds: 12,
        db_statement_timeout_ms: 0,
      },
    });
    render(<InfrastructureSettingsPage />);

    fireEvent.change(screen.getByLabelText("Log Level"), { target: { value: "debug" } });
    expect(setFieldMock).toHaveBeenCalledWith("celery_log_level", "debug");
    fireEvent.change(screen.getByLabelText("Log Format"), { target: { value: "console" } });
    expect(setFieldMock).toHaveBeenCalledWith("log_format", "console");

    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(saveMock).toHaveBeenCalledTimes(1));
    expect(lastPayload).toMatchObject({
      celery_log_level: "debug",
      log_format: "console",
      celery_worker_concurrency: 3,
      db_pool_timeout_seconds: 12,
      db_statement_timeout_ms: 0,
    });
    expect(lastPayload).not.toHaveProperty("sync_run_retention_days");
    expect(lastPayload).not.toHaveProperty("retention_batch_size");
  });

  it("renders retention restart notice listing affected settings after save", () => {
    setupForm({ restartRequired: ["sync_run_retention_days", "retention_batch_size"] });
    render(<InfrastructureSettingsPage />);

    const notice = screen.getByRole("status", { name: "" });
    expect(notice).toHaveTextContent("Restart required to apply changes");
    expect(notice).toHaveTextContent("Restart the Celery worker to apply");
    expect(notice).toHaveTextContent("Sync run retention days");
    expect(notice).toHaveTextContent("Retention batch size");
    expect(notice).toHaveTextContent(/worker maintenance sweeps use the stored values/i);
  });

  it("renders an API+worker restart notice for logging and DB pool changes", () => {
    setupForm({
      restartRequired: ["celery_log_level", "db_pool_timeout_seconds"],
    });
    render(<InfrastructureSettingsPage />);

    const notice = screen.getByRole("status", { name: "" });
    expect(notice).toHaveTextContent("Restart the API and Celery worker processes");
    expect(notice).toHaveTextContent("Log level");
    expect(notice).toHaveTextContent("Database pool timeout");
    expect(notice).toHaveTextContent(/read when the API and Celery worker processes start/i);
  });

  it("renders a worker-only restart notice for worker concurrency", () => {
    setupForm({ restartRequired: ["celery_worker_concurrency"] });
    render(<InfrastructureSettingsPage />);

    const notice = screen.getByRole("status", { name: "" });
    expect(notice).toHaveTextContent("Restart the Celery worker to apply");
    expect(notice).toHaveTextContent("Worker concurrency");
    expect(notice).toHaveTextContent(/applied when the Celery worker process starts/i);
  });

  it("validates numeric ranges and renders a focused error summary with matching inline errors", async () => {
    setupForm({
      isDirty: true,
      values: {
        ...BASE_VALUES,
        retention_batch_size: 0,
        ytmusic_explore_timeout_seconds: 0,
        max_bulk_operations: 1001,
        db_statement_timeout_ms: -1,
      },
    });
    render(<InfrastructureSettingsPage />);

    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    const heading = await screen.findByText("Please fix the following problems");
    const summary = heading.closest('[role="alert"]') as HTMLElement;
    await waitFor(() => expect(summary).toHaveFocus());
    expect(screen.getAllByText("Enter a whole number between 1 and 10000")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "Enter a whole number between 1 and 10000" }),
    ).toHaveAttribute("href", "#retention-batch-size");
    expect(screen.getAllByText("Enter a whole number of at least 1")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "Enter a whole number of at least 1" }),
    ).toHaveAttribute("href", "#ytmusic-explore-timeout");
    expect(screen.getAllByText("Enter a whole number between 1 and 1000")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "Enter a whole number between 1 and 1000" }),
    ).toHaveAttribute("href", "#max-bulk-operations");
    expect(screen.getAllByText("Enter a whole number of at least 0")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "Enter a whole number of at least 0" }),
    ).toHaveAttribute("href", "#db-statement-timeout-ms");
    expect(document.title).toBe("Error: Infrastructure");
    expect(saveMock).not.toHaveBeenCalled();
  });

  it("maps server field errors to inline errors and summary links", () => {
    setupForm({
      fieldErrors: {
        audit_log_retention_days: "Server validation message",
        celery_log_level: "Log level validation message",
      },
    });
    render(<InfrastructureSettingsPage />);

    expect(screen.getAllByText("Server validation message")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Server validation message" })).toHaveAttribute(
      "href",
      "#audit-log-retention-days",
    );
    expect(screen.getAllByText("Log level validation message")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Log level validation message" })).toHaveAttribute(
      "href",
      "#celery-log-level",
    );
  });

  it("uses h2 for top-level group headings", () => {
    render(<InfrastructureSettingsPage />);

    for (const name of [
      "Retention",
      "Caching & limits",
      "Advanced: Timeouts & sessions",
      "Logging",
      "Worker & Database",
    ]) {
      expect(screen.getByRole("heading", { name, level: 2 })).toBeInTheDocument();
    }
  });

  it("starts advanced groups collapsed and expands the group named by the hash", async () => {
    render(<InfrastructureSettingsPage />);
    const panel = document.getElementById("timeouts-sessions-panel") as HTMLElement;
    const toggle = screen.getByRole("button", { name: "Advanced: Timeouts & sessions" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(panel).toHaveAttribute("hidden");

    act(() => {
      window.history.replaceState(null, "", "#timeouts-sessions");
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    });

    await waitFor(() => expect(toggle).toHaveAttribute("aria-expanded", "true"));
    expect(panel).not.toHaveAttribute("hidden");
  });

  it("expands a manually collapsed group when its summary error link is activated", () => {
    setupForm({ fieldErrors: { audit_log_retention_days: "Server validation message" } });
    render(<InfrastructureSettingsPage />);

    const toggle = screen.getByRole("button", { name: "Retention" });
    const panel = document.getElementById("retention-panel") as HTMLElement;
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(panel).toHaveAttribute("hidden");

    fireEvent.click(screen.getByRole("link", { name: "Server validation message" }));

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(panel).not.toHaveAttribute("hidden");
    expect(screen.getByLabelText("Audit Log Retention (days)")).toHaveFocus();
  });

  it("clears a stale local validation error when its numeric field changes", async () => {
    setupForm({
      isDirty: true,
      values: { ...BASE_VALUES, retention_batch_size: 0 },
    });
    render(<InfrastructureSettingsPage />);
    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
    expect(await screen.findByText("Please fix the following problem")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Retention Batch Size"), {
      target: { value: "500" },
    });

    await waitFor(() =>
      expect(
        screen.queryByText("Enter a whole number between 1 and 10000"),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText("Please fix the following problem")).not.toBeInTheDocument();
  });

  it("disables Reset when clean and invokes reset when dirty", () => {
    setupForm({ isDirty: false });
    const { unmount } = render(<InfrastructureSettingsPage />);
    expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
    unmount();

    setupForm({ isDirty: true });
    render(<InfrastructureSettingsPage />);
    const resetButton = screen.getByRole("button", { name: "Discard" });
    expect(resetButton).toBeEnabled();
    fireEvent.click(resetButton);
    expect(resetMock).toHaveBeenCalledTimes(1);
  });
});

describe("InfrastructureSettings accessibility", () => {
  it("has no serious axe violations", async () => {
    setupForm();
    const { container } = render(<InfrastructureSettingsPage />);
    await expectNoSeriousAxeViolations(container);
  });
});
