/** Node type registry - defines all available nodes and their config forms. */

export type PortType = "any" | "string" | "number" | "boolean" | "dict" | "list" | "track";

export interface PortDef {
  id: string;
  label: string;
  type: PortType;
}

export interface NodeTypeDef {
  type: string;
  label: string;
  colorToken: string;
  icon: string;
  category: "input-output" | "string" | "logic" | "plex" | "external" | "match";
  inputs: PortDef[];
  outputs: PortDef[];
  defaultConfig: Record<string, unknown>;
  configFields?: ConfigFieldDef[];
}

export interface ConfigFieldDef {
  key: string;
  label: string;
  type: "text" | "number" | "boolean" | "select" | "slider" | "checkbox_list" | "strategies";
  default: unknown;
  options?: { label: string; value: string | number }[];
  min?: number;
  max?: number;
  step?: number;
  visibleWhen?: { key: string; value: string };
}

export const TRACK_FIELD_OPTIONS = [
  { label: "Raw value", value: "value" },
  { label: "Title", value: "title" },
  { label: "Artist", value: "artist_name" },
  { label: "Album", value: "album_name" },
];

export const STRING_OP_OPTIONS = [
  { label: "Lowercase", value: "lowercase" },
  { label: "Uppercase", value: "uppercase" },
  { label: "Trim", value: "trim" },
  { label: "Replace", value: "replace" },
  { label: "Regex replace", value: "regex_replace" },
  { label: "Regex match", value: "regex_match" },
  { label: "Regex extract", value: "regex_extract" },
  { label: "Contains", value: "contains" },
  { label: "Split", value: "split" },
  { label: "Join", value: "join" },
  { label: "Substring", value: "substring" },
];

export const NODE_TYPE_DEFS: Record<string, NodeTypeDef> = {
  // ────────────────────────────────────────────────────────
  // Curated UI metadata for every backend registered type. Config keys,
  // defaults and enums mirror the per-type config models in
  // src/app/match_rules/schema.py and the handlers in src/app/core/nodes/.
  // ────────────────────────────────────────────────────────

  // ── Transform (prepare/normalize data) ──
  transform: {
    type: "transform",
    label: "Transform",
    colorToken: "--graph-node-string",
    icon: "✏️",
    category: "string",
    inputs: [{ id: "in", label: "Input", type: "any" }],
    outputs: [{ id: "out", label: "Output", type: "any" }],
    defaultConfig: { field: "value", target_field: "value", operation: "lowercase" },
    configFields: [
      {
        key: "field",
        label: "Source field",
        type: "select",
        default: "value",
        options: TRACK_FIELD_OPTIONS,
      },
      {
        key: "target_field",
        label: "Target field",
        type: "select",
        default: "value",
        options: TRACK_FIELD_OPTIONS,
      },
      {
        key: "operation",
        label: "Operation",
        type: "select",
        default: "lowercase",
        options: STRING_OP_OPTIONS,
      },
      // Replace-specific
      {
        key: "find",
        label: "Find",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "replace" },
      },
      {
        key: "replacement",
        label: "Replacement",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "replace" },
      },
      {
        key: "case_sensitive",
        label: "Case sensitive",
        type: "boolean",
        default: false,
        visibleWhen: { key: "operation", value: "replace" },
      },
      // Regex-specific
      {
        key: "pattern",
        label: "Pattern",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "regex_replace" },
      },
      {
        key: "replacement",
        label: "Replacement",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "regex_replace" },
      },
      {
        key: "pattern",
        label: "Pattern",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "regex_match" },
      },
      {
        key: "case_sensitive",
        label: "Case sensitive",
        type: "boolean",
        default: false,
        visibleWhen: { key: "operation", value: "regex_match" },
      },
      {
        key: "pattern",
        label: "Pattern",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "regex_extract" },
      },
      {
        key: "group",
        label: "Group",
        type: "number",
        default: 0,
        visibleWhen: { key: "operation", value: "regex_extract" },
      },
      // Contains-specific
      {
        key: "substring",
        label: "Substring",
        type: "text",
        default: "",
        visibleWhen: { key: "operation", value: "contains" },
      },
      {
        key: "case_sensitive",
        label: "Case sensitive",
        type: "boolean",
        default: false,
        visibleWhen: { key: "operation", value: "contains" },
      },
      // Split/Join-specific
      {
        key: "delimiter",
        label: "Delimiter",
        type: "text",
        default: ",",
        visibleWhen: { key: "operation", value: "split" },
      },
      {
        key: "delimiter",
        label: "Delimiter",
        type: "text",
        default: ", ",
        visibleWhen: { key: "operation", value: "join" },
      },
      // Substring-specific
      {
        key: "start",
        label: "Start",
        type: "number",
        default: 0,
        visibleWhen: { key: "operation", value: "substring" },
      },
      {
        key: "end",
        label: "End",
        type: "number",
        default: 0,
        visibleWhen: { key: "operation", value: "substring" },
      },
    ],
  },

  // ── Search (query Plex library) ──
  search: {
    type: "search",
    label: "Search",
    colorToken: "--graph-node-plex",
    icon: "🔍",
    category: "plex",
    inputs: [{ id: "in", label: "Track", type: "track" }],
    outputs: [{ id: "out", label: "Results", type: "list" }],
    defaultConfig: {
      fields: ["search_title", "search_artist", "search_album"],
      max_results: 50,
    },
    configFields: [
      {
        key: "fields",
        label: "Fields to search",
        type: "checkbox_list",
        default: ["search_title", "search_artist", "search_album"],
        options: [
          { label: "Title", value: "search_title" },
          { label: "Artist", value: "search_artist" },
          { label: "Album", value: "search_album" },
        ],
      },
      { key: "max_results", label: "Max results", type: "number", default: 50, min: 1, max: 500 },
    ],
  },

  // ── Track source / constant / output ──
  track_source: {
    type: "track_source",
    label: "Track Source",
    colorToken: "--graph-node-input",
    icon: "♫",
    category: "input-output",
    inputs: [],
    outputs: [{ id: "out", label: "Track", type: "track" }],
    defaultConfig: {},
  },
  constant: {
    type: "constant",
    label: "Constant",
    colorToken: "--graph-node-input",
    icon: "🔢",
    category: "input-output",
    inputs: [],
    outputs: [{ id: "out", label: "Value", type: "any" }],
    defaultConfig: { value: "" },
    configFields: [{ key: "value", label: "Value", type: "text", default: "" }],
  },
  match_output: {
    type: "match_output",
    label: "Match Output",
    colorToken: "--graph-node-input",
    icon: "✓",
    category: "input-output",
    inputs: [{ id: "in", label: "Match", type: "any" }],
    outputs: [],
    defaultConfig: {},
  },

  // ── Plex search (legacy search variant) ──
  plex_search: {
    type: "plex_search",
    label: "Plex Search",
    colorToken: "--graph-node-plex",
    icon: "🔍",
    category: "plex",
    inputs: [{ id: "in", label: "Track", type: "track" }],
    outputs: [{ id: "out", label: "Results", type: "list" }],
    defaultConfig: { search_type: "title_artist_album", max_results: 50 },
    configFields: [
      {
        key: "search_type",
        label: "Search type",
        type: "select",
        default: "title_artist_album",
        options: [
          { label: "Title + artist + album", value: "title_artist_album" },
          { label: "Title + artist", value: "title_artist" },
          { label: "Artist + album", value: "artist_album" },
          { label: "Title only", value: "title_only" },
          { label: "Artist only", value: "artist_only" },
          { label: "Artist tracks", value: "artist_tracks" },
          { label: "Album only", value: "album_only" },
        ],
      },
      { key: "max_results", label: "Max results", type: "number", default: 50, min: 1, max: 500 },
    ],
  },

  // ── Match nodes (replace the phantom "compare" type) ──
  // Handles mirror the backend registry's in/out handles; nodeTypes.test.ts
  // checks them (and every config option/default) against nodeTypes.snapshot.json.
  match_fuzzy: {
    type: "match_fuzzy",
    label: "Match Fuzzy",
    colorToken: "--graph-node-compare",
    icon: "≈",
    category: "match",
    inputs: [
      { id: "candidates", label: "Candidates", type: "list" },
      { id: "in", label: "Input", type: "list" },
      { id: "reference", label: "Reference", type: "track" },
    ],
    outputs: [{ id: "out", label: "Match", type: "dict" }],
    defaultConfig: { title_threshold: 0.75, title_weight: 0.6, artist_weight: 0.4 },
    configFields: [
      {
        key: "title_threshold",
        label: "Title threshold",
        type: "slider",
        default: 0.75,
        min: 0,
        max: 1,
        step: 0.05,
      },
      {
        key: "title_weight",
        label: "Title weight",
        type: "slider",
        default: 0.6,
        min: 0,
        max: 1,
        step: 0.05,
      },
      {
        key: "artist_weight",
        label: "Artist weight",
        type: "slider",
        default: 0.4,
        min: 0,
        max: 1,
        step: 0.05,
      },
    ],
  },
  match_album: {
    type: "match_album",
    label: "Match Album",
    colorToken: "--graph-node-compare",
    icon: "💿",
    category: "match",
    inputs: [
      { id: "candidates", label: "Candidates", type: "list" },
      { id: "in", label: "Input", type: "list" },
      { id: "reference", label: "Reference", type: "track" },
    ],
    outputs: [{ id: "out", label: "Match", type: "dict" }],
    defaultConfig: { strategy: "exact", threshold: 0.7 },
    configFields: [
      {
        key: "strategy",
        label: "Album strategy",
        type: "select",
        default: "exact",
        options: [
          { label: "Exact", value: "exact" },
          { label: "Contains", value: "contains" },
          { label: "Fuzzy", value: "fuzzy" },
        ],
      },
      {
        key: "threshold",
        label: "Threshold",
        type: "slider",
        default: 0.7,
        min: 0,
        max: 1,
        step: 0.05,
      },
    ],
  },
  match_composite: {
    type: "match_composite",
    label: "Match Composite",
    colorToken: "--graph-node-compare",
    icon: "🧩",
    category: "match",
    inputs: [
      { id: "candidates", label: "Candidates", type: "list" },
      { id: "in", label: "Input", type: "list" },
      { id: "reference", label: "Reference", type: "track" },
    ],
    outputs: [{ id: "out", label: "Match", type: "dict" }],
    defaultConfig: {
      strategies: defaultCompositeStrategies(),
      require_all: false,
    },
    configFields: [
      { key: "strategies", label: "Strategies", type: "strategies", default: [] },
      { key: "require_all", label: "Require all strategies", type: "boolean", default: false },
      {
        key: "mode",
        label: "Mode",
        type: "select",
        default: "sequential",
        options: [
          { label: "Sequential", value: "sequential" },
          { label: "Intersection", value: "intersection" },
        ],
      },
    ],
  },

  // ── Similarity / threshold / filter ──
  similarity: {
    type: "similarity",
    label: "Similarity",
    colorToken: "--graph-node-logic",
    icon: "％",
    category: "logic",
    inputs: [
      { id: "a", label: "A", type: "string" },
      { id: "b", label: "B", type: "string" },
      { id: "in", label: "Input", type: "string" },
    ],
    outputs: [{ id: "out", label: "Score", type: "number" }],
    defaultConfig: { algorithm: "jaccard" },
    configFields: [
      {
        key: "algorithm",
        label: "Algorithm",
        type: "select",
        default: "jaccard",
        options: [
          { label: "Exact", value: "exact" },
          { label: "Substring", value: "substring" },
          { label: "Jaccard", value: "jaccard" },
          { label: "Token sort", value: "token_sort" },
        ],
      },
    ],
  },
  threshold: {
    type: "threshold",
    label: "Threshold",
    colorToken: "--graph-node-logic",
    icon: "🚦",
    category: "logic",
    inputs: [{ id: "in", label: "Input", type: "number" }],
    outputs: [{ id: "out", label: "Output", type: "number" }],
    defaultConfig: { threshold: 0.75 },
    configFields: [
      {
        key: "threshold",
        label: "Threshold",
        type: "slider",
        default: 0.75,
        min: 0,
        max: 1,
        step: 0.05,
      },
    ],
  },
  filter: {
    type: "filter",
    label: "Filter",
    colorToken: "--graph-node-logic",
    icon: "⏷",
    category: "logic",
    inputs: [
      { id: "candidates", label: "Candidates", type: "list" },
      { id: "in", label: "Input", type: "list" },
      { id: "reference", label: "Reference", type: "track" },
    ],
    outputs: [{ id: "out", label: "Filtered", type: "list" }],
    defaultConfig: { field: "artist_name", threshold: 0.6, substring_score: 0.85 },
    configFields: [
      {
        key: "field",
        label: "Field to compare",
        type: "select",
        default: "artist_name",
        options: [
          { label: "Title", value: "title" },
          { label: "Artist", value: "artist_name" },
          { label: "Album", value: "album_name" },
        ],
      },
      {
        key: "threshold",
        label: "Threshold",
        type: "slider",
        default: 0.6,
        min: 0,
        max: 1,
        step: 0.05,
      },
      {
        key: "substring_score",
        label: "Substring score",
        type: "slider",
        default: 0.85,
        min: 0,
        max: 1,
        step: 0.05,
      },
    ],
  },

  // ── Logic ──
  logic_op: {
    type: "logic_op",
    label: "Logic Op",
    colorToken: "--graph-node-logic",
    icon: "∧∨",
    category: "logic",
    inputs: [
      { id: "a", label: "A", type: "boolean" },
      { id: "b", label: "B", type: "boolean" },
      { id: "in", label: "Input", type: "any" },
      { id: "condition", label: "Condition", type: "boolean" },
      { id: "true", label: "True value", type: "any" },
      { id: "false", label: "False value", type: "any" },
    ],
    outputs: [
      { id: "out", label: "Output", type: "boolean" },
      { id: "true", label: "True", type: "any" },
      { id: "false", label: "False", type: "any" },
    ],
    defaultConfig: { operation: "and" },
    configFields: [
      {
        key: "operation",
        label: "Operation",
        type: "select",
        default: "and",
        options: [
          { label: "AND", value: "and" },
          { label: "OR", value: "or" },
          { label: "NOT", value: "not" },
          { label: "If / else", value: "if_else" },
        ],
      },
    ],
  },
};

/**
 * Node types surfaced first in the palette. Every entry must be a backend
 * registered type (guarded by nodeTypes.test.ts against the snapshot); the
 * phantom ``compare`` entry that used to live here is replaced by the real
 * match types, which carry the config fields the backend handlers read.
 */
export const ESSENTIAL_NODES: ReadonlySet<string> = new Set([
  "track_source",
  "transform",
  "search",
  "match_fuzzy",
  "match_album",
  "match_composite",
  "match_output",
]);

/** Real backend types that decide whether a test trace matched. */
export const MATCH_NODE_TYPES: ReadonlySet<string> = new Set([
  "match_fuzzy",
  "match_album",
  "match_composite",
]);

export function isMatchNodeType(nodeType: string): boolean {
  return MATCH_NODE_TYPES.has(nodeType);
}

export interface CompositeStrategy {
  type: string;
  title_threshold?: number;
  title_weight?: number;
  artist_weight?: number;
  strategy?: string;
  threshold?: number;
}

/** Default strategies for a new match_composite node (fuzzy, as shipped). */
export function defaultCompositeStrategies(): CompositeStrategy[] {
  return [{ type: "fuzzy", title_threshold: 0.75, title_weight: 0.6, artist_weight: 0.4 }];
}

export function updateStrategyAt(
  strategies: CompositeStrategy[],
  index: number,
  patch: Partial<CompositeStrategy>,
): CompositeStrategy[] {
  return strategies.map((strategy, i) => (i === index ? { ...strategy, ...patch } : strategy));
}

/**
 * Generic definition for a backend node type without hand-written UI metadata.
 *
 * The backend registry decides which types exist; this keeps an un-styled type
 * renderable and inspectable instead of surfacing it as an unknown node.
 */
export function genericNodeDef(type: string, labelHint?: string): NodeTypeDef {
  const label =
    labelHint && labelHint.length > 0
      ? labelHint
      : type
          .split("_")
          .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
          .join(" ");
  return {
    type,
    label,
    colorToken: "--graph-node-string",
    icon: "⚙️",
    category: "logic",
    inputs: [{ id: "in", label: "Input", type: "any" }],
    outputs: [{ id: "out", label: "Output", type: "any" }],
    defaultConfig: {},
  };
}

export interface ResolveNodeDefOptions {
  /** Production builds degrade to a generic def; other modes fail loud. */
  production?: boolean;
  warn?: (message: string) => void;
}

/**
 * Resolve a definition for *type* from *defs*.
 *
 * Unknown types are a contract break between the backend registry and this
 * UI metadata: fail loud outside production, and in production fall back to
 * a generic def with a warning so an existing rule still renders.
 */
export function resolveNodeDef(
  type: string,
  defs: Record<string, NodeTypeDef> = NODE_TYPE_DEFS,
  options: ResolveNodeDefOptions = {},
): NodeTypeDef {
  const def = defs[type];
  if (def) return def;
  const message = `Unknown node type "${type}": no UI definition (backend registry and frontend metadata have drifted).`;
  if (!options.production) {
    throw new Error(message);
  }
  (options.warn ?? console.warn)(message);
  return genericNodeDef(type);
}

export function getNodeDef(type: string): NodeTypeDef {
  return resolveNodeDef(type, NODE_TYPE_DEFS, {
    production: import.meta.env.MODE === "production",
  });
}

/**
 * Backend node metadata from ``GET /v1/match-rules/nodes``.
 *
 * The registry payload now carries the handler's capability contract
 * (handles, match/candidate/reference flags and config JSON schema) in
 * addition to ``{type, name}``; curated defs keyed by type still supply the
 * editable fields for known types, and endpoint-only types get a generic def
 * whose ports come from the backend handles.
 */
export interface NodeEndpointDescriptor {
  type: string;
  name: string;
  in_handles?: string[];
  out_handles?: string[];
  emits_match?: boolean;
  produces_candidates?: boolean;
  accepts_reference?: boolean;
  config_schema?: Record<string, unknown> | null;
}

function handleLabel(handle: string): string {
  if (handle === "in") return "Input";
  if (handle === "out") return "Output";
  return handle
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

function portsFromHandles(handles: readonly string[] | undefined, fallback: string): PortDef[] {
  const resolved = handles ?? [fallback];
  return resolved.map((handle) => ({ id: handle, label: handleLabel(handle), type: "any" }));
}

export function nodeDefFromEndpoint(node: NodeEndpointDescriptor): NodeTypeDef {
  const curated = NODE_TYPE_DEFS[node.type];
  if (curated) return curated;
  const label = node.name
    .replace(/Node$/, "")
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .trim();
  const base = genericNodeDef(node.type, label.length > 0 ? label : undefined);
  return {
    ...base,
    inputs: portsFromHandles(node.in_handles, "in"),
    outputs: portsFromHandles(node.out_handles, "out"),
  };
}

export function buildNodeDefs(
  nodes: readonly NodeEndpointDescriptor[],
): Record<string, NodeTypeDef> {
  const defs: Record<string, NodeTypeDef> = {};
  for (const node of nodes) {
    defs[node.type] = nodeDefFromEndpoint(node);
  }
  return defs;
}

export function getVisibleConfigFields(
  def: NodeTypeDef,
  config: Record<string, unknown>,
): ConfigFieldDef[] {
  if (!def.configFields) return [];
  return def.configFields.filter((f) => {
    if (!f.visibleWhen) return true;
    return config[f.visibleWhen.key] === f.visibleWhen.value;
  });
}
