import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { createQueryClient } from "../api/query-client";
import { QUERY_KEYS } from "../api/query-keys";
import { expectNoSeriousAxeViolations } from "../test/axe";
import { server } from "../test/server";
import { LoginPage } from "./Login";

const loginMock = vi.fn();

vi.mock("../contexts/AuthContext", () => ({
  useAuth: () => ({ login: loginMock, requireAuth: true, loading: false, user: null }),
}));

const OIDC_CONFIG = "/api/auth/oidc/config";
const SSO_NAME = "Sign in with single sign-on";

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

interface RenderLoginOptions {
  errorKey?: string;
  from?: string;
}

function renderLogin({ errorKey, from }: RenderLoginOptions = {}) {
  const search = errorKey ? `?error=${encodeURIComponent(errorKey)}` : "";
  const entry =
    from === undefined
      ? { pathname: "/login", search }
      : { pathname: "/login", search, state: { from } };
  const client = createTestClient();
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <LoginPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...result, client };
}

async function waitForConfigProbe(client: ReturnType<typeof createTestClient>) {
  await waitFor(() => {
    const state = client.getQueryState(QUERY_KEYS.oidcConfig);
    expect(["success", "error"]).toContain(state?.status);
    expect(state?.fetchStatus).toBe("idle");
  });
}

function mockOidcConfig(enabled: boolean) {
  server.use(http.get(OIDC_CONFIG, () => HttpResponse.json({ enabled })));
}

describe("LoginPage error query param", () => {
  beforeEach(() => {
    loginMock.mockReset();
  });

  it.each(["toString", "constructor", "__proto__", "prototype", "hasOwnProperty"])(
    "renders a generic message for hostile key %s instead of a prototype member",
    async (key) => {
      const { client } = renderLogin({ errorKey: key });
      await waitForConfigProbe(client);
      expect(screen.getByText("An error occurred.")).toBeInTheDocument();
    },
  );

  it("renders the specific message for a known error key", async () => {
    const { client } = renderLogin({ errorKey: "not_authorized" });
    await waitForConfigProbe(client);
    expect(
      screen.getByText("Your Plex account is not authorized to access this application."),
    ).toBeInTheDocument();
  });

  it.each([
    ["oidc_failed", "Single sign-on failed. Please try again."],
    ["oidc_invalid_state", "Single sign-on session expired. Please try logging in again."],
    [
      "oidc_not_authorized",
      "Your single sign-on account is not authorized to access this application.",
    ],
  ])("renders the OIDC message for %s", async (key, message) => {
    const { client } = renderLogin({ errorKey: key });
    await waitForConfigProbe(client);
    expect(screen.getByText(message)).toBeInTheDocument();
  });

  it("has no serious axe violations (with error alert and SSO action)", async () => {
    mockOidcConfig(true);
    const { container, client } = renderLogin({ errorKey: "auth_failed" });
    await waitForConfigProbe(client);
    expect(screen.getByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: SSO_NAME })).toBeInTheDocument();
    await expectNoSeriousAxeViolations(container);
  });

  it("renders no alert without an error param", async () => {
    const { client } = renderLogin();
    await waitForConfigProbe(client);
    expect(screen.queryByText("An error occurred.")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
  });
});

describe("LoginPage OIDC sign-in action", () => {
  beforeEach(() => {
    loginMock.mockReset();
  });

  it("renders the SSO action below Plex with the encoded post-login next path", async () => {
    mockOidcConfig(true);
    const from = "/syncs?sync=1&tab=Plex";
    const { client } = renderLogin({ from });
    await waitForConfigProbe(client);

    const plex = screen.getByRole("button", { name: /sign in with plex/i });
    const sso = screen.getByRole("link", { name: SSO_NAME });
    expect(sso).toHaveAttribute("href", `/api/auth/oidc/login?next=${encodeURIComponent(from)}`);
    expect(plex.compareDocumentPosition(sso) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("keeps the exact sync/target deep link for Plex sign-in without tokens in the URL", async () => {
    mockOidcConfig(false);
    const from = "/syncs?sync=42&tab=Plex";
    const { client } = renderLogin({ from });
    await waitForConfigProbe(client);

    const plex = screen.getByRole("button", { name: /sign in with plex/i });
    fireEvent.click(plex);

    expect(loginMock).toHaveBeenCalledWith(from);
    expect(from).not.toMatch(/token/i);
  });

  it("defaults the SSO next path to / when there is no post-login state", async () => {
    mockOidcConfig(true);
    const { client } = renderLogin();
    await waitForConfigProbe(client);
    expect(screen.getByRole("link", { name: SSO_NAME })).toHaveAttribute(
      "href",
      "/api/auth/oidc/login?next=%2F",
    );
  });

  it("hides the SSO action while the config probe is loading", async () => {
    let resolveConfig: (enabled: boolean) => void = () => {};
    const pendingConfig = new Promise<boolean>((resolve) => {
      resolveConfig = resolve;
    });
    server.use(
      http.get(OIDC_CONFIG, async () => HttpResponse.json({ enabled: await pendingConfig })),
    );
    const { client } = renderLogin();
    await waitFor(() =>
      expect(client.getQueryState(QUERY_KEYS.oidcConfig)?.fetchStatus).toBe("fetching"),
    );
    expect(screen.getByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: SSO_NAME })).not.toBeInTheDocument();

    resolveConfig(true);
    await waitForConfigProbe(client);
    expect(screen.getByRole("link", { name: SSO_NAME })).toBeInTheDocument();
  });

  it("hides the SSO action when the config probe reports disabled", async () => {
    let calls = 0;
    server.use(
      http.get(OIDC_CONFIG, () => {
        calls += 1;
        return HttpResponse.json({ enabled: false });
      }),
    );
    const { client } = renderLogin();
    await waitForConfigProbe(client);

    expect(calls).toBe(1);
    expect(screen.getByRole("button", { name: /sign in with plex/i })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: SSO_NAME })).not.toBeInTheDocument();
  });

  it("hides the SSO action on a probe error while the Plex button still works", async () => {
    server.use(http.get(OIDC_CONFIG, () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
    const from = "/audit";
    const { client } = renderLogin({ from });
    await waitForConfigProbe(client);

    expect(screen.queryByRole("link", { name: SSO_NAME })).not.toBeInTheDocument();
    const plex = screen.getByRole("button", { name: /sign in with plex/i });
    fireEvent.click(plex);
    expect(loginMock).toHaveBeenCalledWith(from);
  });
});
