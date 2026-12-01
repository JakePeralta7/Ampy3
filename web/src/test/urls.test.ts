import { describe, expect, it } from "vitest";
import { isSafeHttpUrl, safeImageUrl } from "../lib/urls";

describe("isSafeHttpUrl", () => {
  it("allows http(s) and app-relative URLs", () => {
    expect(isSafeHttpUrl("https://images.example.com/cover.jpg")).toBe(true);
    expect(isSafeHttpUrl("http://localhost:8000/api/art")).toBe(true);
    expect(isSafeHttpUrl("/images/cover.jpg")).toBe(true);
  });

  it("rejects non-http schemes and blank values", () => {
    expect(isSafeHttpUrl("javascript:alert(1)")).toBe(false);
    expect(isSafeHttpUrl("data:image/svg+xml,<svg/>")).toBe(false);
    expect(isSafeHttpUrl("")).toBe(false);
    expect(isSafeHttpUrl("  ")).toBe(false);
    expect(isSafeHttpUrl(null)).toBe(false);
  });
});

describe("safeImageUrl", () => {
  it("returns only allowed image URLs", () => {
    expect(safeImageUrl("https://images.example.com/cover.jpg")).toBe(
      "https://images.example.com/cover.jpg",
    );
    expect(safeImageUrl("javascript:alert(1)")).toBeUndefined();
  });
});
