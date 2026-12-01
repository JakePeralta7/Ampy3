import { describe, expect, it } from "vitest";
import { parsePositiveInt } from "../lib/numbers";

describe("parsePositiveInt", () => {
  it("accepts positive whole numbers", () => {
    expect(parsePositiveInt(1)).toBe(1);
    expect(parsePositiveInt(300)).toBe(300);
  });

  it("rejects empty, fractional and non-positive values", () => {
    expect(parsePositiveInt("")).toBeNull();
    expect(parsePositiveInt(0)).toBeNull();
    expect(parsePositiveInt(-2)).toBeNull();
    expect(parsePositiveInt(1.5)).toBeNull();
  });

  it("enforces an optional upper bound", () => {
    expect(parsePositiveInt(8760, 8760)).toBe(8760);
    expect(parsePositiveInt(8761, 8760)).toBeNull();
  });
});
