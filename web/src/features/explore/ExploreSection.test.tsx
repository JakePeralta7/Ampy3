import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { ExploreItemOut } from "../../api/explore";
import { expectNoSeriousAxeViolations } from "../../test/axe";
import { ExploreSection } from "./ExploreSection";

const item: ExploreItemOut = {
  id: "item-1",
  title: "Featured Mix",
  subtitle: "Various artists",
  item_type: "playlist",
  thumbnail_url: null,
  url: null,
  source_id: "youtube_music",
};

describe("ExploreSection", () => {
  it("renders cards and ignores unsafe see-all links", () => {
    render(
      <ExploreSection
        title="Featured"
        items={[item]}
        onSelect={vi.fn()}
        seeAllLink="javascript:alert(1)"
      />,
    );

    expect(screen.getByText("Featured Mix")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /view all/i })).not.toBeInTheDocument();
  });

  it("has no serious axe violations on the card rail", async () => {
    const { container } = render(
      <ExploreSection title="Featured" items={[item]} onSelect={vi.fn()} />,
    );

    await expectNoSeriousAxeViolations(container);
  });

  it("renders allowed see-all links and reports card selection", () => {
    const onSelect = vi.fn();
    render(
      <ExploreSection
        title="Featured"
        items={[item]}
        onSelect={onSelect}
        seeAllLink="https://music.example.com/all"
      />,
    );

    expect(screen.getByRole("link", { name: /view all/i })).toHaveAttribute(
      "href",
      "https://music.example.com/all",
    );
    expect(screen.getByRole("region", { name: "Featured" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Featured Mix/i }));
    expect(onSelect).toHaveBeenCalledWith(item);
  });
});
