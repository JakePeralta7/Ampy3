import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useSettingsForm } from "../hooks/useSettingsForm";
import { ServerSettingsPage } from "./ServerSettings";

vi.mock("../hooks/useSettingsForm", () => ({ useSettingsForm: vi.fn() }));

const useSettingsFormMock = vi.mocked(useSettingsForm);
const saveMock = vi.fn();
let lastPayload: Record<string, unknown> | null = null;

function setupForm({
  values = { app_url: "https://ampy3.example.test", plex_client_id: "ampy3-client" },
  fieldErrors = {},
}: {
  values?: Record<string, unknown>;
  fieldErrors?: Record<string, string>;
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
    restartRequired: [],
    success: false,
    setField: vi.fn(),
    save: saveMock,
    setError: vi.fn(),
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

  it("maps server field errors to the matching inputs", () => {
    setupForm({
      fieldErrors: { app_url: "App URL must be an absolute http(s) URL" },
    });
    render(<ServerSettingsPage />);

    expect(screen.getByText("App URL must be an absolute http(s) URL")).toBeInTheDocument();
  });
});
