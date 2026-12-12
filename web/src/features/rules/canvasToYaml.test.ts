import { describe, expect, it } from "vitest";

import type { MatchRuleCanvas } from "../../api/rules";
import { canvasToYaml } from "./canvasToYaml";

/**
 * Minimal parser for the subset canvasToYaml emits (the frontend has no YAML
 * dependency). Enough to prove a round-trip: nodes with type/label/config
 * (config values are single-line JSON, which is valid YAML flow style) and
 * edges with from/to/handles. The backend round-trip through
 * validate_rule_yaml is covered in tests/test_match_rules.py.
 */
function parseEmittedYaml(yaml: string): {
  name: string;
  nodes: Record<string, { type: string; label?: string; config?: Record<string, unknown> }>;
  edges: { from: string; to: string; source_handle?: string; target_handle?: string }[];
} {
  const lines = yaml.split("\n");
  let name = "";
  const nodes: Record<string, { type: string; label?: string; config?: Record<string, unknown> }> =
    {};
  const edges: { from: string; to: string; source_handle?: string; target_handle?: string }[] = [];

  let section: "nodes" | "edges" | null = null;
  let currentNode: string | null = null;
  let inConfig = false;
  let currentEdge: {
    from: string;
    to: string;
    source_handle?: string;
    target_handle?: string;
  } | null = null;

  const unquote = (value: string) =>
    value.startsWith('"') ? (JSON.parse(value) as string) : value;

  for (const line of lines) {
    if (line.startsWith("name:")) {
      name = unquote(line.slice("name:".length).trim());
    } else if (line === "nodes:") {
      section = "nodes";
      inConfig = false;
    } else if (line === "edges:") {
      section = "edges";
      if (currentEdge) edges.push(currentEdge);
      currentEdge = null;
    } else if (section === "nodes") {
      const nodeMatch = line.match(/^ {2}("(?:[^"\\]|\\.)*"|[A-Za-z0-9_-]+):$/);
      const configMatch = line.match(/^ {6}("(?:[^"\\]|\\.)*"|[A-Za-z0-9_-]+): (.+)$/);
      const typeMatch = line.match(/^ {4}type: (.+)$/);
      const labelMatch = line.match(/^ {4}label: (.+)$/);
      if (nodeMatch?.[1]) {
        currentNode = unquote(nodeMatch[1]);
        nodes[currentNode] = { type: "" };
        inConfig = false;
      } else if (currentNode && configMatch?.[1] && inConfig) {
        const node = nodes[currentNode];
        if (node) {
          node.config = node.config ?? {};
          node.config[unquote(configMatch[1])] = JSON.parse(configMatch[2] ?? "null");
        }
      } else if (currentNode && line.trim() === "config:") {
        inConfig = true;
        nodes[currentNode].config = {};
      } else if (currentNode && typeMatch?.[1]) {
        nodes[currentNode].type = typeMatch[1];
        inConfig = false;
      } else if (currentNode && labelMatch?.[1]) {
        nodes[currentNode].label = unquote(labelMatch[1].trim());
        inConfig = false;
      }
    } else if (section === "edges") {
      const fromMatch = line.match(/^ {2}- from: (.+)$/);
      const toMatch = line.match(/^ {4}to: (.+)$/);
      const sourceHandleMatch = line.match(/^ {4}source_handle: (.+)$/);
      const targetHandleMatch = line.match(/^ {4}target_handle: (.+)$/);
      if (fromMatch?.[1]) {
        if (currentEdge) edges.push(currentEdge);
        currentEdge = { from: unquote(fromMatch[1].trim()), to: "" };
      } else if (currentEdge && toMatch?.[1]) {
        currentEdge.to = unquote(toMatch[1].trim());
      } else if (currentEdge && sourceHandleMatch?.[1]) {
        currentEdge.source_handle = sourceHandleMatch[1].trim();
      } else if (currentEdge && targetHandleMatch?.[1]) {
        currentEdge.target_handle = targetHandleMatch[1].trim();
      }
    }
  }
  if (currentEdge) edges.push(currentEdge);
  return { name, nodes, edges };
}

const CANVAS: MatchRuleCanvas = {
  nodes: [
    { id: "source", type: "track_source", position: { x: 0, y: 0 }, config: {} },
    {
      id: "search",
      type: "search",
      position: { x: 220, y: 0 },
      label: "Find candidates",
      config: { fields: ["search_title", "search_artist"], max_results: 25 },
    },
    {
      id: "match",
      type: "match_composite",
      position: { x: 440, y: 0 },
      // Default label for the type: must NOT be emitted as a rename.
      label: "Match Composite",
      config: {
        strategies: [
          { type: "fuzzy", title_threshold: 0.8, title_weight: 0.5, artist_weight: 0.5 },
          { type: "album", strategy: "contains", threshold: 0.6 },
        ],
        require_all: true,
      },
    },
    { id: "output", type: "match_output", position: { x: 660, y: 0 }, config: {} },
  ],
  edges: [
    {
      id: "e1",
      source: "source",
      target: "search",
      sourceHandle: "out",
      targetHandle: "in",
    },
    {
      id: "e2",
      source: "search",
      target: "match",
      sourceHandle: "out",
      targetHandle: "candidates",
    },
    { id: "e3", source: "match", target: "output" },
  ],
};

describe("canvasToYaml", () => {
  it("round-trips nodes, configs, labels and edges", () => {
    const yaml = canvasToYaml("My Rule", CANVAS, "A description");
    const parsed = parseEmittedYaml(yaml);

    expect(parsed.name).toBe("My Rule");
    expect(Object.keys(parsed.nodes)).toEqual(["source", "search", "match", "output"]);
    expect(parsed.nodes.search?.type).toBe("search");
    // Renamed node keeps its label.
    expect(parsed.nodes.search?.label).toBe("Find candidates");
    // Untouched nodes carry no label.
    expect(parsed.nodes.source?.label).toBeUndefined();
    expect(parsed.nodes.match?.label).toBeUndefined();
    expect(parsed.nodes.search?.config).toEqual({
      fields: ["search_title", "search_artist"],
      max_results: 25,
    });
    expect(parsed.nodes.match?.config).toEqual({
      strategies: [
        { type: "fuzzy", title_threshold: 0.8, title_weight: 0.5, artist_weight: 0.5 },
        { type: "album", strategy: "contains", threshold: 0.6 },
      ],
      require_all: true,
    });
    expect(parsed.edges).toEqual([
      { from: "source", to: "search" },
      { from: "search", to: "match", target_handle: "candidates" },
      { from: "match", to: "output" },
    ]);
  });

  it("never stores positions", () => {
    const yaml = canvasToYaml("My Rule", CANVAS);
    expect(yaml).not.toContain("position:");
  });

  it("omits empty config blocks and the description when absent", () => {
    const yaml = canvasToYaml(
      "Bare",
      {
        nodes: [{ id: "only", type: "constant", position: { x: 1, y: 2 }, config: {} }],
        edges: [],
      },
      null,
    );
    const parsed = parseEmittedYaml(yaml);
    expect(parsed.nodes.only).toEqual({ type: "constant" });
    expect(yaml).not.toContain("description:");
    expect(yaml).not.toContain("config:");
  });
});
