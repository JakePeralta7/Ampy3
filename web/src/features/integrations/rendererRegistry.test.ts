import { describe, expect, it } from "vitest";

import { ConnectionCard as DispatchConnectionCard } from "./dispatch/ConnectionCard";
import { ConnectionCard as LidarrConnectionCard } from "./lidarr/ConnectionCard";
import {
  createIntegrationRendererRegistry,
  getIntegrationRenderer,
  type IntegrationRenderer,
  integrationRendererRegistry,
} from "./rendererRegistry";

const FakeRenderer = () => null;
const OtherRenderer = () => null;

describe("integration renderer registry", () => {
  it("registers the Dispatch and Lidarr renderers and leaves unknown ids unregistered", () => {
    expect(getIntegrationRenderer("dispatch")).toBe(DispatchConnectionCard);
    expect(getIntegrationRenderer(" dispatch ")).toBe(DispatchConnectionCard);
    expect(getIntegrationRenderer("lidarr")).toBe(LidarrConnectionCard);
    expect(getIntegrationRenderer(" lidarr ")).toBe(LidarrConnectionCard);
    expect(integrationRendererRegistry.ids()).toEqual(["dispatch", "lidarr"]);
    expect(getIntegrationRenderer("acme")).toBeUndefined();
    expect(getIntegrationRenderer("   ")).toBeUndefined();
    expect(Object.isFrozen(integrationRendererRegistry)).toBe(true);
  });

  it("normalizes ids on registration and lookup and rejects empty or duplicate ids", () => {
    const registry = createIntegrationRendererRegistry([["  fake  ", FakeRenderer]]);

    expect(registry.get("fake")).toBe(FakeRenderer);
    expect(registry.get(" fake ")).toBe(FakeRenderer);
    expect(registry.has("fake")).toBe(true);
    expect(registry.has(" fake ")).toBe(true);
    expect(registry.ids()).toEqual(["fake"]);
    expect(registry.get("")).toBeUndefined();
    expect(registry.has("   ")).toBe(false);

    expect(() => createIntegrationRendererRegistry([[" ", FakeRenderer]])).toThrow(
      /must not be empty/,
    );
    expect(() =>
      createIntegrationRendererRegistry([
        ["fake", FakeRenderer],
        [" fake ", OtherRenderer],
      ]),
    ).toThrow(/already registered/);
  });

  it("freezes the facade and id list and isolates registries from input mutations", () => {
    const entries: Array<[string, IntegrationRenderer]> = [["fake", FakeRenderer]];
    const registry = createIntegrationRendererRegistry(entries);
    entries.push(["other", OtherRenderer]);
    entries[0][0] = "mutated";

    expect(registry.get("fake")).toBe(FakeRenderer);
    expect(registry.get("mutated")).toBeUndefined();
    expect(registry.get("other")).toBeUndefined();
    expect(Object.isFrozen(registry)).toBe(true);
    expect("register" in registry).toBe(false);
    expect(() => {
      (registry as unknown as { get: () => undefined }).get = () => undefined;
    }).toThrow();

    const ids = registry.ids();
    expect(ids).toEqual(["fake"]);
    expect(Object.isFrozen(ids)).toBe(true);
    expect(() => (ids as string[]).push("other")).toThrow();
    expect(registry.ids()).toEqual(["fake"]);
    expect(registry.get("other")).toBeUndefined();

    const separate = createIntegrationRendererRegistry([["other", OtherRenderer]]);
    expect(separate.get("other")).toBe(OtherRenderer);
    expect(separate.get("fake")).toBeUndefined();
  });
});
