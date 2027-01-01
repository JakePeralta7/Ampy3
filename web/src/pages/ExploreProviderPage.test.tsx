import { QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";
import { createQueryClient } from "../api/query-client";
import { server } from "../test/server";
import { ExploreDefaultRedirect, ExploreProviderPage } from "./ExploreProviderPage";

const PROVIDERS = [
  {
    provider_id: "youtube_music",
    display_name: "YouTube Music",
    anonymous: true,
    auth_required: false,
  },
  { provider_id: "deezer", display_name: "Deezer", anonymous: true, auth_required: false },
];

function item(id: string) {
  return {
    id,
    title: `Item ${id}`,
    subtitle: "",
    item_type: "playlist",
    thumbnail_url: null,
    url: null,
    source_id: "youtube_music",
  };
}

function PathDisplay() {
  const { pathname } = useLocation();
  return <span data-testid="pathname">{pathname}</span>;
}

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

function Wrapper({ children, path }: { children: ReactNode; path: string }) {
  return (
    <QueryClientProvider client={createTestClient()}>
      <MemoryRouter initialEntries={[path]}>
        {children}
        <PathDisplay />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

function renderAt(path: string) {
  return render(
    <Wrapper path={path}>
      <Routes>
        <Route path="/explore" element={<ExploreDefaultRedirect />} />
        <Route path="/explore/:providerId" element={<ExploreProviderPage />} />
      </Routes>
    </Wrapper>,
  );
}

describe("Explore provider routes", () => {
  beforeEach(() => {
    server.use(
      http.get("/api/v1/explore/providers", () => HttpResponse.json(PROVIDERS)),
      http.get("/api/v1/settings/", () => HttpResponse.json({ ytmusic_auth_set: true })),
      http.get("/api/v1/explore/home", ({ request }) => {
        const provider = new URL(request.url).searchParams.get("provider") ?? "";
        return HttpResponse.json({
          sections: [{ title: provider, items: [item(`${provider}-hero`)], see_all_link: null }],
        });
      }),
      http.get("/api/v1/explore/charts", () =>
        HttpResponse.json({ top_songs: [], top_artists: [], top_videos: [] }),
      ),
      http.get("/api/v1/explore/moods", () => HttpResponse.json([])),
    );
  });

  it("defaults /explore to the first available provider, not a hardcoded one", async () => {
    server.use(
      http.get("/api/v1/explore/providers", () => HttpResponse.json([...PROVIDERS].reverse())),
    );

    renderAt("/explore");

    await waitFor(() =>
      expect(screen.getByTestId("pathname")).toHaveTextContent("/explore/deezer"),
    );
    expect(await screen.findByText("Discover music from Deezer")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Deezer" })).toBeInTheDocument();
  });

  it("renders the requested provider by ID", async () => {
    renderAt("/explore/youtube_music");

    expect(await screen.findByText("Discover music from YouTube Music")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "YouTube Music" })).toBeInTheDocument();
    expect(screen.getByTestId("pathname")).toHaveTextContent("/explore/youtube_music");
  });

  it("redirects the legacy /explore/ytmusic route to the provider ID", async () => {
    renderAt("/explore/ytmusic");

    await waitFor(() =>
      expect(screen.getByTestId("pathname")).toHaveTextContent("/explore/youtube_music"),
    );
    expect(await screen.findByText("Discover music from YouTube Music")).toBeInTheDocument();
  });

  it("shows a clear state for an unknown provider", async () => {
    renderAt("/explore/unknown");

    expect(await screen.findByText('No provider is registered for "unknown".')).toBeInTheDocument();
  });

  it("reports a provider-list failure as an error with retry, not an authoritative empty state", async () => {
    let fail = true;
    server.use(
      http.get("/api/v1/explore/providers", () => {
        if (fail) return HttpResponse.json({ detail: "providers down" }, { status: 503 });
        return HttpResponse.json(PROVIDERS);
      }),
    );

    renderAt("/explore/unknown");

    expect(await screen.findByText("Couldn't load Explore providers")).toBeInTheDocument();
    expect(screen.queryByText('No provider is registered for "unknown".')).not.toBeInTheDocument();
    expect(
      screen.queryByText("No music discovery providers are currently registered."),
    ).not.toBeInTheDocument();

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: /try again/i }));

    expect(await screen.findByText('No provider is registered for "unknown".')).toBeInTheDocument();
  });

  it("reports a provider-list failure on /explore instead of claiming no providers exist", async () => {
    server.use(
      http.get("/api/v1/explore/providers", () =>
        HttpResponse.json({ detail: "providers down" }, { status: 503 }),
      ),
    );

    renderAt("/explore");

    expect(await screen.findByText("Couldn't load Explore providers")).toBeInTheDocument();
    expect(
      screen.queryByText("No music discovery providers are currently registered."),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /try again/i })).toBeInTheDocument();
  });
});
