import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useSettingsForm } from "../hooks/useSettingsForm";
import { ServerSettingsPage } from "./ServerSettings";

vi.mock("../hooks/useSettingsForm", () => ({ useSettingsForm: vi.fn() }));

const useSettingsFormMock = vi.mocked(useSettingsForm);
const saveMock = vi.fn();
const resetMock = vi.fn();
const setErrorMock = vi.fn();
let lastPayload: Record<string, unknown> | null = null;

function setupForm({
  values = { app_url: "https://ampy3.example.test", plex_client_id: "ampy3-client" },
  fieldErrors = {},
  isDirty = false,
}: {
  values?: Record<string, unknown>;
  fieldErrors?: Record<string, string>;
  isDirty?: boolean;
} = {}) {
  lastPayload = null;
  saveMock.mockImplementation(async (build: (values: Record<string, unknown>) => unknown) => {
    lastPayload = build(values) as Record<string, unknown>;
    return true;
  });
  useSettingsFormMock.mockReturnValue({
    values,
    settings: values,
    loading: false,
    saving: false,
    error: null,
    fieldErrors,
    isDirty,
    restartRequired: [],
    success: false,
    setField: vi.fn(),
    reset: resetMock,
    save: saveMock,
    setError: setErrorMock,
    setSuccess: vi.fn(),
    reload: vi.fn(async () => {}),
  } as never);
}

describe("ServerSettings", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupForm();
  });

  it("keeps app_url and plex_client_id editable and submits only those keys", async () => {
    setupForm({ isDirty: true });
    render(<ServerSettingsPage />);

    expect(screen.getByLabelText("App URL")).toHaveValue("https://ampy3.example.test");
    expect(screen.getByLabelText("Plex Client ID")).toHaveValue("ampy3-client");
    expect(screen.queryByText(/restart required/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /save changes/i }));

    await waitFor(() => expect(saveMock).toHaveBeenCalledTimes(1));
    expect(lastPayload).toEqual({
      app_url: "https://ampy3.example.test",
      plex_client_id: "ampy3-client",
    });
  });

  it("maps server field errors to the matching inputs and error summary", () => {
    setupForm({
      fieldErrors: { app_url: "App URL must be an absolute http(s) URL" },
    });
    render(<ServerSettingsPage />);

    expect(screen.getAllByText("App URL must be an absolute http(s) URL")).toHaveLength(2);
    expect(
      screen.getByRole("link", { name: "App URL must be an absolute http(s) URL" }),
    ).toHaveAttribute("href", "#app-url");
  });

  it("disables Reset when clean and invokes reset when dirty", () => {
    setupForm({ isDirty: false });
    const { unmount } = render(<ServerSettingsPage />);
    expect(screen.getByRole("button", { name: "Discard" })).toBeDisabled();
    unmount();

    setupForm({ isDirty: true });
    render(<ServerSettingsPage />);
    const resetButton = screen.getByRole("button", { name: "Discard" });
    expect(resetButton).toBeEnabled();
    fireEvent.click(resetButton);
    expect(resetMock).toHaveBeenCalledTimes(1);
  });
});

describe("ServerSettings accessibility", () => {
  it("has no serious axe violations", async () => {
    setupForm();
    const { container } = render(<ServerSettingsPage />);
    await expectNoSeriousAxeViolations(container);
  });
});
