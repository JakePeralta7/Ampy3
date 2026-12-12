import { render, screen } from "@testing-library/react";
import { RouterProvider } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiGet } from "./api/client";
import { settingsAPI } from "./api/settings";
import { createAppBrowserRouter, routes } from "./router";

vi.mock("./api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api/client")>();
  return { ...actual, apiGet: vi.fn() };
});

const apiGetMock = vi.mocked(apiGet);

/**
 * No-session stub for every endpoint except the public setup-status probe:
 * /auth/me and the settings GET both 401, exactly as on a fresh install.
 */
function stubNoSession(secretKeySet: boolean) {
  apiGetMock.mockImplementation(async (endpoint: string) => {
    if (endpoint === "/v1/settings/setup-status") {
      return { secret_key_set: secretKeySet } as never;
    }
    throw new ApiError("unauthenticated", 401);
  });
}

function renderAppAtRoot() {
  window.history.pushState({}, "", "/");
  const router = createAppBrowserRouter();
  render(<RouterProvider router={router} />);
  return router;
}

describe("app router", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    settingsAPI.invalidateCachedSettings();
    settingsAPI.invalidateCachedSetupStatus();
  });

  it("builds a data router rooted at the app layout with all page routes as children", () => {
    const router = createAppBrowserRouter();

    // The blocker-capable router exists and carries the full route table.
    expect(router).toBeDefined();
    const root = router.routes[0];
    expect(root?.path).toBe("/");
    expect(root?.children?.length).toBe(routes.length);
    const childPaths = root?.children?.map((child) => child.path) ?? [];
    expect(childPaths).toContain("/settings");
    expect(childPaths).toContain("/login");
  });

  it("fresh install (no session, setup incomplete) lands on /setup through the shipped guard order", async () => {
    stubNoSession(false);

    const router = renderAppAtRoot();

    expect(await screen.findByText("Welcome to Ampy3")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/setup");
  });

  it("configured install without a session lands on /login through the shipped guard order", async () => {
    stubNoSession(true);

    const router = renderAppAtRoot();

    expect(await screen.findByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
  });
});
