import { describe, expect, it } from "vitest";

import { genericNodeDef, getNodeDef, NODE_TYPE_DEFS } from "./nodeTypes";
import snapshot from "./nodeTypes.snapshot.json";

describe("node type registry", () => {
  it("does not define a type the backend does not register", () => {
    // A phantom type here becomes a rule the API rejects with a 422.
    const registered = new Set(snapshot.types);
    const phantom = Object.keys(NODE_TYPE_DEFS).filter((type) => !registered.has(type));

    expect(phantom).toEqual([]);
  });

  it("can render every registered backend type", () => {
    for (const type of snapshot.types) {
      const def = getNodeDef(type);
      expect(def.type).toBe(type);
      expect(def.label.length).toBeGreaterThan(0);
    }
  });

  it("falls back to a generic definition for types without UI metadata", () => {
    const def = getNodeDef("match_composite");

    expect(def).toEqual(genericNodeDef("match_composite"));
    expect(def.label).toBe("Match Composite");
    expect(def.inputs.length).toBeGreaterThan(0);
  });

  it("keeps hand-written metadata for the curated types", () => {
    expect(NODE_TYPE_DEFS.search.label).toBe("Search");
    expect(NODE_TYPE_DEFS.transform.label).toBe("Transform");
  });

  it("uses the config keys the backend nodes read", () => {
    // SearchNode reads config["fields"]; the old UI wrote fields_to_search.
    expect(Object.keys(NODE_TYPE_DEFS.search.defaultConfig)).toContain("fields");
    expect(NODE_TYPE_DEFS.search.defaultConfig).not.toHaveProperty("fields_to_search");
  });
});
