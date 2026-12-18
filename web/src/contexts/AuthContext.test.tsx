import { QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { QUERY_KEYS } from "../api/query-keys";
import { emitUnauthorized, RETURN_TO_KEY } from "../lib/authEvents";
import { server } from "../test/server";
import { AuthProvider, useAuth } from "./AuthContext";

// Auth session probe over MSW: suppressed 401 fails closed to anonymous
// without bouncing; a failed re-probe never nullifies the authenticated
// cache (T40 lesson); the global 401 handler clears it and routes.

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

function Probe() {
  const { user, loading, requireAuth } = useAuth();
  const location = useLocation();
  return (
    <div>
      <span>{loading ? "loading" : user ? `user:${user.username}` : "anon"}</span>
      <span>{`requireAuth:${String(requireAuth)}`}</span>
      <span>{`path:${location.pathname}${location.search}`}</span>
    </div>
  );
}

function renderAuth(initialEntry = "/") {
  return render(
    <QueryClientProvider client={clientHolder.current}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <AuthProvider>
          <Routes>
            <Route path="/" element={<Probe />} />
            <Route path="/login" element={<div>login-page</div>} />
            <Route path="/syncs" element={<Probe />} />
          </Routes>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const ME = {
  plex_user_id: "1",
  username: "admin",
  email: null,
  thumb: null,
  require_auth: true,
};

describe("AuthProvider (TanStack session probe)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    clientHolder.current = createTestClient();
  });

  it("exposes the authenticated user from the /me probe", async () => {
    server.use(http.get("/api/auth/me", () => HttpResponse.json(ME)));

    renderAuth();

    expect(await screen.findByText("user:admin")).toBeInTheDocument();
    expect(screen.getByText("requireAuth:true")).toBeInTheDocument();
  });

  it("a suppressed 401 fails closed to anonymous without bouncing", async () => {
    server.use(
      http.get("/api/auth/me", () =>
        HttpResponse.json({ detail: "unauthenticated" }, { status: 401 }),
      ),
    );

    renderAuth();

    expect(await screen.findByText("anon")).toBeInTheDocument();
    expect(screen.getByText("path:/")).toBeInTheDocument();
    expect(screen.queryByText("login-page")).not.toBeInTheDocument();
  });

  it("honors require_auth=false from the probe payload", async () => {
    server.use(http.get("/api/auth/me", () => HttpResponse.json({ ...ME, require_auth: false })));

    renderAuth();

    expect(await screen.findByText("user:admin")).toBeInTheDocument();
    expect(screen.getByText("requireAuth:false")).toBeInTheDocument();
  });

  it("a failed re-probe does not nullify the authenticated cache", async () => {
    let calls = 0;
    server.use(
      http.get("/api/auth/me", () => {
        calls += 1;
        return HttpResponse.json(ME);
      }),
    );

    renderAuth();
    expect(await screen.findByText("user:admin")).toBeInTheDocument();

    server.use(
      http.get("/api/auth/me", () => {
        calls += 1;
        return HttpResponse.json({ detail: "boom" }, { status: 500 });
      }),
    );
    await act(async () => {
      await clientHolder.current.invalidateQueries({ queryKey: QUERY_KEYS.authMe });
    });

    await waitFor(() => expect(calls).toBeGreaterThan(1));
    expect(screen.getByText("user:admin")).toBeInTheDocument();
    expect(screen.queryByText("anon")).not.toBeInTheDocument();
  });

  it("restores the exact sync/target deep link after Plex sign-in", async () => {
    const deepLink = "/syncs?sync=42&tab=Plex";
    sessionStorage.setItem(RETURN_TO_KEY, deepLink);
    server.use(http.get("/api/auth/me", () => HttpResponse.json(ME)));

    renderAuth("/login");

    expect(await screen.findByText(`path:${deepLink}`)).toBeInTheDocument();
    expect(sessionStorage.getItem(RETURN_TO_KEY)).toBeNull();
  });

  it("the global unauthorized handler clears the user and routes to /login without refetching /me", async () => {
    let calls = 0;
    server.use(
      http.get("/api/auth/me", () => {
        calls += 1;
        return HttpResponse.json(ME);
      }),
    );

    renderAuth();
    expect(await screen.findByText("user:admin")).toBeInTheDocument();

    await act(async () => {
      emitUnauthorized();
    });

    expect(await screen.findByText("login-page")).toBeInTheDocument();
    expect(calls).toBe(1);
  });
});
