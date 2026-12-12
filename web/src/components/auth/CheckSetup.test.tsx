import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import { settingsAPI } from "../../api/settings";
import { useAuth } from "../../contexts/AuthContext";
import { CheckSetup } from "./CheckSetup";

vi.mock("../../contexts/AuthContext", () => ({
  useAuth: vi.fn(),
}));

vi.mock("../../api/settings", () => ({
  settingsAPI: {
    getCachedSettings: vi.fn(),
    getCachedSettingsSnapshot: vi.fn(() => null),
    invalidateCachedSettings: vi.fn(),
  },
}));

const useAuthMock = vi.mocked(useAuth);
const getCachedSettings = vi.mocked(settingsAPI.getCachedSettings);
const invalidateCachedSettings = vi.mocked(settingsAPI.invalidateCachedSettings);

function authedUser() {
  useAuthMock.mockReturnValue({
    user: { plex_user_id: "u1", username: "owner", email: null, thumb: null },
    requireAuth: true,
    loading: false,
    login: vi.fn(),
    logout: vi.fn(async () => {}),
  });
}

function renderGuarded() {
  return render(
    <MemoryRouter initialEntries={["/"]}>
      <Routes>
        <Route
          path="/"
          element={
            <CheckSetup>
              <div>protected-content</div>
            </CheckSetup>
          }
        />
        <Route path="/setup" element={<div>setup-wizard</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("CheckSetup", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(settingsAPI.getCachedSettingsSnapshot).mockReturnValue(null);
  });

  it("without a session, defers to ProtectedRoute instead of probing or redirecting to setup", async () => {
    useAuthMock.mockReturnValue({
      user: null,
      requireAuth: true,
      loading: false,
      login: vi.fn(),
      logout: vi.fn(async () => {}),
    });

    renderGuarded();

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(getCachedSettings).not.toHaveBeenCalled();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
  });

  it("treats a 401 probe as unauthenticated (children pass through), not as incomplete setup", async () => {
    authedUser();
    getCachedSettings.mockRejectedValueOnce(new ApiError("unauthenticated", 401));

    renderGuarded();

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
  });

  it("redirects to /setup only on a definitive secret_key_set=false", async () => {
    authedUser();
    getCachedSettings.mockResolvedValueOnce({ secret_key_set: false } as never);

    renderGuarded();

    expect(await screen.findByText("setup-wizard")).toBeInTheDocument();
  });

  it("on a 500/network failure shows a retryable error instead of redirecting to /setup", async () => {
    authedUser();
    getCachedSettings.mockRejectedValueOnce(new ApiError("HTTP 500: boom", 500));

    renderGuarded();

    expect(await screen.findByText(/HTTP 500: boom/)).toBeInTheDocument();
    expect(screen.queryByText("protected-content")).not.toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();

    // Retry forces a fresh probe (cache invalidated) and can recover.
    getCachedSettings.mockResolvedValueOnce({ secret_key_set: true } as never);
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(invalidateCachedSettings).toHaveBeenCalled();
    await waitFor(() => expect(getCachedSettings).toHaveBeenCalledTimes(2));
  });
});
