import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { getSourceLabel } from "../lib/presentation";
import {
  SourceCatalogProvider,
  shouldLoadSourceCatalog,
  useSourceCatalog,
} from "./SourceCatalogContext";

const { sourceQuery } = vi.hoisted(() => ({ sourceQuery: vi.fn() }));

vi.mock("../hooks/useSourceCatalog", () => ({
  useSourceCatalog: (enabled: boolean) => sourceQuery(enabled),
}));

function SourceLabel() {
  const catalog = useSourceCatalog();
  return <span data-testid="source-label">{getSourceLabel("youtube_music", catalog)}</span>;
}

describe("SourceCatalogProvider", () => {
  it("re-renders consumers when the catalog arrives", () => {
    sourceQuery.mockReturnValue({ data: undefined });
    const view = (data: unknown) => {
      sourceQuery.mockReturnValue({ data });
      return (
        <SourceCatalogProvider>
          <SourceLabel />
        </SourceCatalogProvider>
      );
    };

    const { rerender } = render(view(undefined));
    expect(screen.getByTestId("source-label")).toHaveTextContent("YouTube Music");

    rerender(view([{ id: "youtube_music", name: "YT Music (registry)" }]));
    expect(screen.getByTestId("source-label")).toHaveTextContent("YT Music (registry)");
  });

  it("passes the enabled flag to the one catalog query", () => {
    sourceQuery.mockReturnValue({ data: undefined });
    const { rerender } = render(
      <SourceCatalogProvider enabled>
        <SourceLabel />
      </SourceCatalogProvider>,
    );
    expect(sourceQuery).toHaveBeenLastCalledWith(true);

    rerender(
      <SourceCatalogProvider enabled={false}>
        <SourceLabel />
      </SourceCatalogProvider>,
    );
    expect(sourceQuery).toHaveBeenLastCalledWith(false);
  });
});

describe("shouldLoadSourceCatalog", () => {
  const user = { plex_user_id: "u1" };

  it("waits for the auth probe and skips public routes", () => {
    expect(shouldLoadSourceCatalog({ pathname: "/", user, loading: false })).toBe(true);
    expect(shouldLoadSourceCatalog({ pathname: "/", user, loading: true })).toBe(false);
    expect(shouldLoadSourceCatalog({ pathname: "/", user: null, loading: false })).toBe(false);
    expect(shouldLoadSourceCatalog({ pathname: "/login", user, loading: false })).toBe(false);
    expect(shouldLoadSourceCatalog({ pathname: "/setup", user, loading: false })).toBe(false);
  });
});
