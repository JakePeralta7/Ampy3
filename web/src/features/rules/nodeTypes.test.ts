import { describe, expect, it, vi } from "vitest";

import { NODE_COMPONENTS } from "./NodeComponents";
import {
  buildNodeDefs,
  ESSENTIAL_NODES,
  genericNodeDef,
  getNodeDef,
  isMatchNodeType,
  MATCH_NODE_TYPES,
  NODE_TYPE_DEFS,
  type NodeEndpointDescriptor,
  nodeDefFromEndpoint,
  resolveNodeDef,
  updateStrategyAt,
} from "./nodeTypes";
import snapshot from "./nodeTypes.snapshot.json";

const PHANTOM_TYPES = ["compare", "string_op", "pick_best", "sort_by_score"];

type JsonSchema = Record<string, unknown>;

interface SnapshotNode {
  config_schema: JsonSchema | null;
  in_handles: string[];
  out_handles: string[];
  emits_match: boolean;
  produces_candidates: boolean;
  accepts_reference: boolean;
}

const snapshotNodes = snapshot.nodes as Record<string, SnapshotNode>;

/** Full endpoint payload with the capability fields defaulted. */
function endpoint(
  overrides: Partial<NodeEndpointDescriptor> & Pick<NodeEndpointDescriptor, "type" | "name">,
): NodeEndpointDescriptor {
  return {
    in_handles: [],
    out_handles: [],
    emits_match: false,
    produces_candidates: false,
    accepts_reference: false,
    config_schema: null,
    ...overrides,
  };
}

/** Collect every value of *key* nested anywhere in a JSON schema fragment. */
function schemaValues(schema: unknown, key: "enum" | "minimum" | "maximum"): unknown[] {
  const values: unknown[] = [];
  const walk = (value: unknown): void => {
    if (Array.isArray(value)) {
      value.forEach(walk);
      return;
    }
    if (!value || typeof value !== "object") return;
    const record = value as Record<string, unknown>;
    const candidate = record[key];
    if (key === "enum" && Array.isArray(candidate)) values.push(...candidate);
    if ((key === "minimum" || key === "maximum") && typeof candidate === "number") {
      values.push(candidate);
    }
    Object.values(record).forEach(walk);
  };
  walk(schema);
  return values;
}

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

  it("has a curated definition for every snapshot type", () => {
    for (const type of snapshot.types) {
      expect(NODE_TYPE_DEFS[type], `missing UI def for ${type}`).toBeDefined();
    }
  });

  it("registers a canvas component for every snapshot type, and only those", () => {
    const registered = new Set(snapshot.types);
    const componentTypes = Object.keys(NODE_COMPONENTS);

    // Every NODE_COMPONENTS key ∈ snapshot
    expect(componentTypes.filter((type) => !registered.has(type))).toEqual([]);
    // Every snapshot type has a component
    expect(componentTypes.filter((type) => registered.has(type))).toHaveLength(registered.size);
    for (const type of registered) {
      expect(NODE_COMPONENTS[type as keyof typeof NODE_COMPONENTS]).toBeDefined();
    }
  });

  it("keeps ESSENTIAL_NODES within the registered types", () => {
    const registered = new Set(snapshot.types);
    expect([...ESSENTIAL_NODES].filter((type) => !registered.has(type))).toEqual([]);
    expect(ESSENTIAL_NODES.has("compare")).toBe(false);
  });

  it("has no phantom node types anywhere in the registry surface", () => {
    for (const phantom of PHANTOM_TYPES) {
      expect(NODE_TYPE_DEFS[phantom]).toBeUndefined();
      expect(phantom in NODE_COMPONENTS).toBe(false);
      expect(ESSENTIAL_NODES.has(phantom)).toBe(false);
    }
  });

  it("gives the match nodes the config fields the backend handlers read", () => {
    // match_fuzzy -> FuzzyMatchConfig (title_threshold/weights as sliders)
    const fuzzyFields = NODE_TYPE_DEFS.match_fuzzy.configFields ?? [];
    expect(fuzzyFields.map((f) => f.key)).toEqual(
      expect.arrayContaining(["title_threshold", "title_weight", "artist_weight"]),
    );
    expect(NODE_TYPE_DEFS.match_fuzzy.defaultConfig).toMatchObject({
      title_threshold: 0.75,
      title_weight: 0.6,
      artist_weight: 0.4,
    });

    // match_album -> AlbumMatchConfig
    const albumFields = NODE_TYPE_DEFS.match_album.configFields ?? [];
    expect(albumFields.map((f) => f.key)).toEqual(
      expect.arrayContaining(["strategy", "threshold"]),
    );
    expect(NODE_TYPE_DEFS.match_album.defaultConfig).toMatchObject({ strategy: "exact" });

    // match_composite -> CompositeMatchConfig (strategies required, min 1)
    const compositeFields = NODE_TYPE_DEFS.match_composite.configFields ?? [];
    expect(compositeFields.map((f) => f.key)).toEqual(
      expect.arrayContaining(["strategies", "require_all"]),
    );
    const strategies = NODE_TYPE_DEFS.match_composite.defaultConfig.strategies as {
      type: string;
    }[];
    expect(strategies.length).toBeGreaterThanOrEqual(1);
    expect(strategies[0]?.type).toBe("fuzzy");
  });

  it("uses the config keys the backend nodes read", () => {
    // SearchNode reads config["fields"]; the old UI wrote fields_to_search.
    expect(Object.keys(NODE_TYPE_DEFS.search.defaultConfig)).toContain("fields");
    expect(NODE_TYPE_DEFS.search.defaultConfig).not.toHaveProperty("fields_to_search");
    // Backend schema bounds max_results at 500.
    const maxResults = NODE_TYPE_DEFS.search.configFields?.find((f) => f.key === "max_results");
    expect(maxResults?.max).toBe(500);
    // plex_search reads search_type (PlexSearchConfig enum values).
    expect(NODE_TYPE_DEFS.plex_search.defaultConfig).toMatchObject({
      search_type: "title_artist_album",
    });
  });

  it("keeps hand-written metadata for the curated types", () => {
    expect(NODE_TYPE_DEFS.search.label).toBe("Search");
    expect(NODE_TYPE_DEFS.transform.label).toBe("Transform");
    expect(NODE_TYPE_DEFS.match_composite.label).toBe("Match Composite");
  });

  it("fails loud for an unknown type outside production", () => {
    expect(() => getNodeDef("totally_made_up")).toThrow(/Unknown node type "totally_made_up"/);
    expect(() => resolveNodeDef("totally_made_up", NODE_TYPE_DEFS, {})).toThrow(
      /Unknown node type/,
    );
  });

  it("falls back to a generic def with a warning in production", () => {
    const warn = vi.fn();
    const def = resolveNodeDef("totally_made_up", NODE_TYPE_DEFS, {
      production: true,
      warn,
    });

    expect(def).toEqual(genericNodeDef("totally_made_up"));
    expect(warn).toHaveBeenCalledWith(
      expect.stringContaining('Unknown node type "totally_made_up"'),
    );
  });

  it("builds palette defs from the endpoint payload (type + class name only)", () => {
    const defs = buildNodeDefs([
      endpoint({ type: "search", name: "SearchNode" }),
      endpoint({
        type: "brand_new_node",
        name: "BrandNewNode",
        in_handles: ["in"],
        out_handles: ["out"],
      }),
    ]);

    // Known types keep their curated config fields.
    expect(defs.search).toBe(NODE_TYPE_DEFS.search);
    // Endpoint-only types get a generic def labelled from the class name.
    expect(defs.brand_new_node?.label).toBe("Brand New");
    expect(defs.brand_new_node?.inputs.map((port) => port.id)).toEqual(["in"]);
    // Types the endpoint did not return are not offered.
    expect(defs.transform).toBeUndefined();
  });

  it("uses the endpoint handles for uncurated node types", () => {
    const defs = buildNodeDefs([
      endpoint({
        type: "brand_new_node",
        name: "BrandNewNode",
        in_handles: ["a", "b"],
        out_handles: ["out", "true"],
      }),
    ]);

    expect(defs.brand_new_node?.inputs.map((port) => port.id)).toEqual(["a", "b"]);
    expect(defs.brand_new_node?.outputs.map((port) => port.id)).toEqual(["out", "true"]);
  });

  it("derives a generic endpoint def from the class name when uncurated", () => {
    const def = nodeDefFromEndpoint(
      endpoint({ type: "match_composite", name: "CompositeMatchNode" }),
    );
    // Curated wins over the endpoint name.
    expect(def).toBe(NODE_TYPE_DEFS.match_composite);
  });

  it("detects matches via the real backend match types, not compare", () => {
    expect(isMatchNodeType("match_fuzzy")).toBe(true);
    expect(isMatchNodeType("match_album")).toBe(true);
    expect(isMatchNodeType("match_composite")).toBe(true);
    expect(isMatchNodeType("compare")).toBe(false);
    expect(isMatchNodeType("search")).toBe(false);
    for (const type of MATCH_NODE_TYPES) {
      expect(snapshot.types).toContain(type);
    }
  });

  it("updates a composite strategy immutably", () => {
    const strategies = [
      { type: "fuzzy", title_threshold: 0.75 },
      { type: "album", strategy: "exact" },
    ];
    const updated = updateStrategyAt(strategies, 0, { title_threshold: 0.9 });

    expect(updated[0]).toMatchObject({ title_threshold: 0.9 });
    expect(updated[1]).toBe(strategies[1]);
    expect(strategies[0]?.title_threshold).toBe(0.75);
  });

  it("mirrors the backend handles for every curated definition", () => {
    for (const [type, meta] of Object.entries(snapshotNodes)) {
      const def = NODE_TYPE_DEFS[type];
      expect(def, `missing UI def for ${type}`).toBeDefined();
      expect(def.inputs.map((port) => port.id).sort()).toEqual([...meta.in_handles].sort());
      expect(def.outputs.map((port) => port.id).sort()).toEqual([...meta.out_handles].sort());
    }
  });

  it("keeps MATCH_NODE_TYPES aligned with backend match/reference capabilities", () => {
    const backendMatchTypes = Object.entries(snapshotNodes)
      .filter(([, meta]) => meta.emits_match && meta.accepts_reference)
      .map(([type]) => type);

    expect([...MATCH_NODE_TYPES].sort()).toEqual(backendMatchTypes.sort());
  });

  it("keeps every curated config field, option and default aligned with the backend schema", () => {
    for (const [type, meta] of Object.entries(snapshotNodes)) {
      const def = NODE_TYPE_DEFS[type];
      expect(def, `missing UI def for ${type}`).toBeDefined();
      const schema = meta.config_schema;
      if (!schema) continue;
      const properties = (schema.properties ?? {}) as Record<string, unknown>;

      // Every backend config key is surfaced in the UI (field or default).
      for (const key of Object.keys(properties)) {
        const surfaced =
          (def.configFields ?? []).some((field) => field.key === key) || key in def.defaultConfig;
        expect(surfaced, `${type}.${key} from the backend schema is not surfaced in the UI`).toBe(
          true,
        );
      }

      // Every UI default is a real backend config key.
      for (const key of Object.keys(def.defaultConfig)) {
        expect(
          properties[key],
          `${type}.defaultConfig.${key} is not a backend config key`,
        ).toBeDefined();
      }

      for (const field of def.configFields ?? []) {
        const property = properties[field.key];
        expect(
          property,
          `${type}.configFields.${field.key} is not a backend config key`,
        ).toBeDefined();

        const enumValues = schemaValues(property, "enum");
        const options = (field.options ?? []).map((option) => option.value);
        if (options.length > 0 && enumValues.length > 0) {
          expect([...new Set(options)].sort(), `${type}.${field.key} options`).toEqual(
            [...new Set(enumValues)].sort(),
          );
        }
        if (field.type === "select" && enumValues.length > 0) {
          expect(enumValues, `${type}.${field.key} default`).toContain(field.default);
        }
        if (field.type === "checkbox_list" && Array.isArray(field.default)) {
          for (const value of field.default) expect(enumValues).toContain(value);
        }

        const minimums = schemaValues(property, "minimum");
        const maximums = schemaValues(property, "maximum");
        if (field.min !== undefined && minimums.length > 0) expect(minimums).toContain(field.min);
        if (field.max !== undefined && maximums.length > 0) expect(maximums).toContain(field.max);
        if (typeof field.default === "number") {
          const minimum = minimums[0];
          const maximum = maximums[0];
          if (typeof minimum === "number") expect(field.default).toBeGreaterThanOrEqual(minimum);
          if (typeof maximum === "number") expect(field.default).toBeLessThanOrEqual(maximum);
        }
      }
    }
  });
});
