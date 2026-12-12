import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../../api/client";
import { settingsAPI } from "../../api/settings";
import { CheckSetup } from "./CheckSetup";

vi.mock("../../api/settings", () => ({
  settingsAPI: {
    getCachedSetupStatus: vi.fn(),
    getCachedSetupStatusSnapshot: vi.fn(() => null),
    invalidateCachedSetupStatus: vi.fn(),
  },
}));

const getCachedSetupStatus = vi.mocked(settingsAPI.getCachedSetupStatus);
const invalidateCachedSetupStatus = vi.mocked(settingsAPI.invalidateCachedSetupStatus);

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
    vi.mocked(settingsAPI.getCachedSetupStatusSnapshot).mockReturnValue(null);
  });

  it("redirects to /setup on a definitive setup-status secret_key_set=false, with no session", async () => {
    // The public probe answers while unconfigured (the settings GET is
    // denied there), so the wizard is reachable from a fresh install
    // without typing /setup manually.
    getCachedSetupStatus.mockResolvedValueOnce({ secret_key_set: false });

    renderGuarded();

    expect(await screen.findByText("setup-wizard")).toBeInTheDocument();
  });

  it("renders children when the setup-status probe says setup is complete", async () => {
    getCachedSetupStatus.mockResolvedValueOnce({ secret_key_set: true });

    renderGuarded();

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
  });

  it("treats a 401 probe as unauthenticated (children pass through), not as incomplete setup", async () => {
    getCachedSetupStatus.mockRejectedValueOnce(new ApiError("unauthenticated", 401));

    renderGuarded();

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
  });

  it("on a 500/network failure shows a retryable error instead of redirecting to /setup", async () => {
    getCachedSetupStatus.mockRejectedValueOnce(new ApiError("HTTP 500: boom", 500));

    renderGuarded();

    expect(await screen.findByText(/HTTP 500: boom/)).toBeInTheDocument();
    expect(screen.queryByText("protected-content")).not.toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();

    // Retry forces a fresh probe (cache invalidated) and can recover.
    getCachedSetupStatus.mockResolvedValueOnce({ secret_key_set: true });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(invalidateCachedSetupStatus).toHaveBeenCalled();
    await waitFor(() => expect(getCachedSetupStatus).toHaveBeenCalledTimes(2));
  });
});
