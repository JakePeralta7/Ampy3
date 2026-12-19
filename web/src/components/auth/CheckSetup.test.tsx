import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../../api/query-client";
import { QUERY_KEYS } from "../../api/query-keys";
import { type SetupStatus, settingsAPI } from "../../api/settings";
import { invalidateSetupProbes } from "../../hooks/useSetupProbes";
import { makeApiError } from "../../test/apiError";
import { CheckSetup } from "./CheckSetup";

vi.mock("../../api/settings", () => ({
  settingsAPI: {
    getSetupStatus: vi.fn(),
  },
}));

const getSetupStatus = vi.mocked(settingsAPI.getSetupStatus);

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

const clientHolder: { current: ReturnType<typeof createTestClient> } = {
  current: createTestClient(),
};

function renderGuarded() {
  return render(
    <QueryClientProvider client={clientHolder.current}>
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
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("CheckSetup", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    clientHolder.current = createTestClient();
  });

  it("redirects to /setup on a definitive setup-status secret_key_set=false, with no session", async () => {
    // The public probe answers while unconfigured (the settings GET is
    // denied there), so the wizard is reachable from a fresh install
    // without typing /setup manually.
    getSetupStatus.mockResolvedValueOnce({ secret_key_set: false });

    renderGuarded();

    expect(await screen.findByText("setup-wizard")).toBeInTheDocument();
  });

  it("renders children when the setup-status probe says setup is complete", async () => {
    getSetupStatus.mockResolvedValueOnce({ secret_key_set: true });

    renderGuarded();

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
  });

  it("treats a 401 probe as unauthenticated (children pass through), not as incomplete setup", async () => {
    getSetupStatus.mockRejectedValueOnce(makeApiError("unauthenticated", 401));

    renderGuarded();

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
  });

  it("on a 500/network failure shows a retryable error instead of redirecting to /setup", async () => {
    getSetupStatus.mockRejectedValueOnce(makeApiError("HTTP 500: boom", 500));

    renderGuarded();

    expect(await screen.findByText(/HTTP 500: boom/)).toBeInTheDocument();
    expect(screen.queryByText("protected-content")).not.toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();

    // Retry forces a fresh probe and can recover.
    getSetupStatus.mockResolvedValueOnce({ secret_key_set: true });
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));

    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    await waitFor(() => expect(getSetupStatus).toHaveBeenCalledTimes(2));
  });

  it("after probe invalidation, a remount shows loading instead of acting on the stale verdict", async () => {
    clientHolder.current.setQueryData<SetupStatus>(QUERY_KEYS.setupStatus, {
      secret_key_set: false,
    });
    const first = renderGuarded();
    expect(await screen.findByText("setup-wizard")).toBeInTheDocument();
    first.unmount();

    invalidateSetupProbes(clientHolder.current);

    let rejectProbe: (err: unknown) => void = () => {};
    getSetupStatus.mockImplementationOnce(
      () =>
        new Promise<SetupStatus>((_resolve, reject) => {
          rejectProbe = reject;
        }),
    );
    getSetupStatus.mockResolvedValueOnce({ secret_key_set: true });

    renderGuarded();
    await waitFor(() => expect(getSetupStatus).toHaveBeenCalled());
    // Slow refetch in flight: no stale verdict may be acted on.
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();
    expect(screen.queryByText("protected-content")).not.toBeInTheDocument();

    // Failing refetch surfaces the retryable error, still no bounce.
    rejectProbe(makeApiError("HTTP 500: boom", 500));
    expect(await screen.findByText(/HTTP 500: boom/)).toBeInTheDocument();
    expect(screen.queryByText("setup-wizard")).not.toBeInTheDocument();

    // Recovery: Retry with a true verdict renders children.
    fireEvent.click(screen.getByRole("button", { name: /retry/i }));
    expect(await screen.findByText("protected-content")).toBeInTheDocument();
  });

  it("serves a remount from the probe cache without refetching (snapshot semantics)", async () => {
    getSetupStatus.mockResolvedValue({ secret_key_set: true });

    const first = renderGuarded();
    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    first.unmount();

    renderGuarded();
    expect(await screen.findByText("protected-content")).toBeInTheDocument();
    expect(getSetupStatus).toHaveBeenCalledTimes(1);
  });
});
