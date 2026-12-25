import { describe, expect, it } from "vitest";

import { ConnectionCard as DispatchConnectionCard } from "./dispatch/ConnectionCard";
import { createIntegrationRendererRegistry, getIntegrationRenderer } from "./rendererRegistry";

const FakeRenderer = () => null;
const OtherRenderer = () => null;

describe("integration renderer registry", () => {
  it("registers the Dispatch-specific renderer and leaves unknown ids unregistered", () => {
    expect(getIntegrationRenderer("dispatch")).toBe(DispatchConnectionCard);
    expect(getIntegrationRenderer("acme")).toBeUndefined();
  });

  it("rejects empty and duplicate ids and scopes disposers to their own registration", () => {
    const registry = createIntegrationRendererRegistry();

    const dispose = registry.register("fake", FakeRenderer);
    expect(registry.get("fake")).toBe(FakeRenderer);
    expect(registry.has("fake")).toBe(true);
    expect(registry.ids()).toEqual(["fake"]);

    expect(() => registry.register("fake", OtherRenderer)).toThrow(/already registered/);
    expect(() => registry.register("  ", FakeRenderer)).toThrow(/must not be empty/);

    dispose();
    expect(registry.get("fake")).toBeUndefined();
    expect(registry.has("fake")).toBe(false);

    // A stale disposer must not remove a newer registration.
    registry.register("fake", OtherRenderer);
    dispose();
    expect(registry.get("fake")).toBe(OtherRenderer);
  });
});
