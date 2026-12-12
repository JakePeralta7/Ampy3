import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { settingsAPI } from "../api/settings";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { SecuritySettingsPage } from "./SecuritySettings";

vi.mock("../hooks/useSettingsForm", () => ({ useSettingsForm: vi.fn() }));
vi.mock("../api/settings", () => ({
  settingsAPI: {
    rotateSecretKey: vi.fn(),
  },
}));

const useSettingsFormMock = vi.mocked(useSettingsForm);
const rotateSecretKey = vi.mocked(settingsAPI.rotateSecretKey);

describe("SecuritySettings secret rotation", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useSettingsFormMock.mockReturnValue({
      values: { require_auth: true },
      settings: { secret_key_set: true },
      loading: false,
      saving: false,
      error: null,
      success: false,
      setField: vi.fn(),
      save: vi.fn(async () => true),
      setError: vi.fn(),
      setSuccess: vi.fn(),
      reload: vi.fn(async () => {}),
    } as never);
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn(async () => {}) },
    });
  });

  it("requires confirmation spelling out session invalidation before rotating", async () => {
    render(<SecuritySettingsPage />);

    fireEvent.click(screen.getByRole("button", { name: /rotate secret key/i }));

    expect(await screen.findByText(/invalidates every existing session/i)).toBeInTheDocument();
    expect(rotateSecretKey).not.toHaveBeenCalled();
  });

  it("rotates on confirm, then clears the new key from the DOM on copy", async () => {
    rotateSecretKey.mockResolvedValue({
      success: true,
      message: "rotated",
      new_secret_key: "brand-new-secret-key",
    });
    render(<SecuritySettingsPage />);

    fireEvent.click(screen.getByRole("button", { name: /rotate secret key/i }));
    const confirmButtons = await screen.findAllByRole("button", { name: "Rotate Secret Key" });
    fireEvent.click(confirmButtons[confirmButtons.length - 1]);

    expect(await screen.findByText("brand-new-secret-key")).toBeInTheDocument();
    expect(rotateSecretKey).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: /copy/i }));

    await waitFor(() => expect(screen.queryByText("brand-new-secret-key")).not.toBeInTheDocument());
    expect(navigator.clipboard.writeText).toHaveBeenCalledWith("brand-new-secret-key");
  });
});
