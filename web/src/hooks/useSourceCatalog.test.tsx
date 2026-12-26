import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { settingsAPI } from "../api/settings";
import { useAuth } from "../contexts/AuthContext";
import { selectSourceCatalog, shouldLoadSourceCatalog, useSourceCatalog } from "./useSourceCatalog";

vi.mock("../contexts/AuthContext", () => ({ useAuth: vi.fn() }));

const useAuthMock = vi.mocked(useAuth);
const listSources = vi.spyOn(settingsAPI, "listSources");

const USER = {
  plex_user_id: "u1",
  username: "u1",
  email: null,
  thumb: null,
};

let activeClient = createTestClient();
let activePath = "/";

function createTestClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } },
  });
}

function Wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={activeClient}>
      <MemoryRouter initialEntries={[activePath]}>{children}</MemoryRouter>
    </QueryClientProvider>
  );
}

function renderCatalogHook(client = createTestClient(), path = "/") {
  activeClient = client;
  activePath = path;
  return renderHook(() => useSourceCatalog(), { wrapper: Wrapper });
}

function setAuth(user: typeof USER | null, loading = false) {
  useAuthMock.mockReturnValue({
    user,
    loading,
    requireAuth: true,
    login: () => {},
    logout: async () => {},
  });
}

describe("shouldLoadSourceCatalog", () => {
  it("waits for the auth probe and skips public routes", () => {
    expect(shouldLoadSourceCatalog({ pathname: "/", user: USER, loading: false })).toBe(true);
    expect(shouldLoadSourceCatalog({ pathname: "/", user: USER, loading: true })).toBe(false);
    expect(shouldLoadSourceCatalog({ pathname: "/", user: null, loading: false })).toBe(false);
    expect(shouldLoadSourceCatalog({ pathname: "/login", user: USER, loading: false })).toBe(false);
    expect(shouldLoadSourceCatalog({ pathname: "/setup", user: USER, loading: false })).toBe(false);
  });
});

describe("selectSourceCatalog", () => {
  it("returns a stable empty fallback and passes loaded data through", () => {
    const first = selectSourceCatalog(undefined);
    const second = selectSourceCatalog(undefined);
    expect(first).toEqual([]);
    expect(first).toBe(second);

    const catalog = [{ id: "youtube_music", name: "YT Music (registry)" }];
    expect(selectSourceCatalog(catalog)).toBe(catalog);
  });
});

describe("useSourceCatalog", () => {
  beforeEach(() => {
    listSources.mockReset();
    listSources.mockResolvedValue([{ id: "youtube_music", name: "YT Music (registry)" }] as never);
    setAuth(USER);
  });

  it("does not fetch before the auth probe resolves", () => {
    setAuth(null, true);
    const { result } = renderCatalogHook();

    expect(result.current).toEqual([]);
    expect(listSources).not.toHaveBeenCalled();
  });

  it("does not fetch on public routes", () => {
    setAuth(USER);
    const { result } = renderCatalogHook(createTestClient(), "/login");

    expect(result.current).toEqual([]);
    expect(listSources).not.toHaveBeenCalled();
  });

  it("loads once through the shared cache and serves cached data on remount", async () => {
    const client = createTestClient();
    const first = renderCatalogHook(client);
    const second = renderCatalogHook(client);

    await waitFor(() =>
      expect(first.result.current).toEqual([{ id: "youtube_music", name: "YT Music (registry)" }]),
    );
    await waitFor(() => expect(second.result.current).toHaveLength(1));
    expect(listSources).toHaveBeenCalledTimes(1);

    first.unmount();
    second.unmount();
    const remounted = renderCatalogHook(client);
    expect(remounted.result.current).toHaveLength(1);
    expect(listSources).toHaveBeenCalledTimes(1);
  });
});
