import { render, screen, waitFor } from "@testing-library/react";
import { RouterProvider } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { apiGet } from "./api/client";
import { createAppBrowserRouter, routes } from "./router";
import { makeApiError } from "./test/apiError";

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
    throw makeApiError("unauthenticated", 401);
  });
}

/** Authenticated session with a live source catalog; everything else 404s. */
function stubAuthenticated() {
  apiGetMock.mockImplementation(async (endpoint: string) => {
    if (endpoint === "/v1/settings/setup-status") {
      return { secret_key_set: true } as never;
    }
    if (endpoint === "/auth/me") {
      return {
        plex_user_id: "u1",
        username: "u1",
        email: null,
        thumb: null,
        require_auth: true,
      } as never;
    }
    if (endpoint === "/v1/sources/") {
      return [{ id: "deezer", name: "Deezer", auth_required: false, auth_set: null }] as never;
    }
    throw makeApiError("not found", 404);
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
    // Fresh routers below each build a fresh QueryClient, so probe
    // caches never leak between tests.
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
    expect(childPaths).toContain("/missing-artists");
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
    // No session yet: the layout must not fire the catalog query.
    expect(apiGetMock).not.toHaveBeenCalledWith("/v1/sources/");
  });

  it("loads the source catalog once the authenticated layout mounts", async () => {
    stubAuthenticated();

    renderAppAtRoot();

    await waitFor(() => expect(apiGetMock).toHaveBeenCalledWith("/v1/sources/"));
    expect(apiGetMock.mock.calls.filter(([endpoint]) => endpoint === "/v1/sources/")).toHaveLength(
      1,
    );
  });
});
