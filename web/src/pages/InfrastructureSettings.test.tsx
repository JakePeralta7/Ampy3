import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useSettingsForm } from "../hooks/useSettingsForm";
import { InfrastructureSettingsPage } from "./InfrastructureSettings";

vi.mock("../hooks/useSettingsForm", () => ({ useSettingsForm: vi.fn() }));

const useSettingsFormMock = vi.mocked(useSettingsForm);

const BASE_SETTINGS = {
  celery_log_level: "info",
  log_format: "json",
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

  it("renders read-only deployment-managed logging values instead of editable inputs", () => {
    render(<InfrastructureSettingsPage />);

    expect(screen.getByRole("heading", { name: "Retention" })).toBeInTheDocument();
    expect(screen.getByText("Worker restart required")).toBeInTheDocument();
    expect(screen.getByText("Deployment-managed Settings")).toBeInTheDocument();
    expect(screen.getByText("info")).toBeInTheDocument();
    expect(screen.getByText("json")).toBeInTheDocument();
    expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Explore Timeout")).toHaveValue(30);
  });

  it("saves only changed retention keys and omits deployment-managed logging fields", async () => {
    setupForm({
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
    expect(lastPayload).toMatchObject({
      source_playlist_cache_ttl_seconds: 600,
      explore_cache_ttl_seconds: 900,
      yt_dlp_timeout: 300,
      ytmusic_explore_timeout_seconds: 30,
      session_ttl_hours: 168,
      sync_run_retention_days: 90,
    });
    expect(lastPayload).not.toHaveProperty("history_retention_enabled");
    expect(lastPayload).not.toHaveProperty("audit_log_retention_days");
    expect(lastPayload).not.toHaveProperty("retention_batch_size");
  });

  it("renders the accessible restart notice listing affected settings after save", () => {
    setupForm({ restartRequired: ["sync_run_retention_days", "retention_batch_size"] });
    render(<InfrastructureSettingsPage />);

    const notice = screen.getByRole("status", { name: "" });
    expect(notice).toHaveTextContent("Restart required to apply changes");
    expect(notice).toHaveTextContent("Restart the Celery worker to apply");
    expect(notice).toHaveTextContent("Sync run retention days");
    expect(notice).toHaveTextContent("Retention batch size");
    expect(notice).toHaveTextContent(/worker maintenance sweeps use the stored values/i);
  });

  it("validates numeric ranges and renders a focused error summary with matching inline errors", async () => {
    setupForm({
      values: { ...BASE_VALUES, retention_batch_size: 0, ytmusic_explore_timeout_seconds: 0 },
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
    expect(document.title).toBe("Error: Infrastructure");
    expect(saveMock).not.toHaveBeenCalled();
  });

  it("maps server field errors to inline errors and summary links", () => {
    setupForm({
      fieldErrors: { audit_log_retention_days: "Server validation message" },
    });
    render(<InfrastructureSettingsPage />);

    expect(screen.getAllByText("Server validation message")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Server validation message" })).toHaveAttribute(
      "href",
      "#audit-log-retention-days",
    );
  });

  it("clears a stale local validation error when its numeric field changes", async () => {
    setupForm({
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
    expect(screen.getByRole("button", { name: "Reset" })).toBeDisabled();
    unmount();

    setupForm({ isDirty: true });
    render(<InfrastructureSettingsPage />);
    const resetButton = screen.getByRole("button", { name: "Reset" });
    expect(resetButton).toBeEnabled();
    fireEvent.click(resetButton);
    expect(resetMock).toHaveBeenCalledTimes(1);
  });
});
