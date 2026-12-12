import { graphColor } from "@ui";
import { Handle, type Node, type NodeProps, Position } from "@xyflow/react";
import { memo } from "react";
import { getNodeDef, type PortType } from "./nodeTypes";

const PORT_TOKENS: Record<PortType, string> = {
  any: "--graph-port-any",
  string: "--graph-port-string",
  number: "--graph-port-number",
  boolean: "--graph-port-boolean",
  dict: "--graph-port-dict",
  list: "--graph-port-list",
  track: "--graph-port-track",
};

const CATEGORY_TOKENS: Record<string, string> = {
  "input-output": "--graph-node-input",
  string: "--graph-node-string",
  logic: "--graph-node-logic",
  plex: "--graph-node-plex",
  match: "--graph-node-compare",
};

// Prototype-safe token lookup: registry-supplied keys like "toString" must
// fall back instead of resolving inherited Object.prototype members.
function tokenOr(record: Record<string, string>, key: string, fallback: string): string {
  return Object.hasOwn(record, key) ? record[key] : fallback;
}

type NodeData = {
  label: string;
  nodeType: string;
  config: Record<string, unknown>;
  onConfigChange?: (config: Record<string, unknown>) => void;
  isSelected?: boolean;
};

// reactflow v13 parameterizes node props by the node type; these nodes'
// data payload is NodeData (ProgramCanvas builds nodes with exactly it).
type RuleNodeProps = NodeProps<Node<NodeData>>;

function BaseNode({ data, selected }: { data: NodeData; selected: boolean }) {
  const def = getNodeDef(data.nodeType);
  const accentColor = graphColor(
    def ? tokenOr(CATEGORY_TOKENS, def.category, "--graph-node-default") : "--graph-node-default",
    "hsl(var(--accent-500))",
  );
  const showConfig = data.config && Object.keys(data.config).length > 0;

  return (
    <div
      className={`min-w-40 rounded-lg border-2 bg-bg-surface shadow-sm ${
        selected ? "border-accent-500 ring-2 ring-accent-500" : "border-border"
      }`}
      style={{ borderTopColor: accentColor, borderTopWidth: 3 }}
    >
      {/* Header */}
      <div
        className="flex items-center gap-1.5 rounded-t-md px-3 py-1.5 text-xs font-semibold text-fg-on-accent"
        style={{ backgroundColor: accentColor }}
      >
        <span>{def?.icon || "◆"}</span>
        <span>{data.label || def?.label || data.nodeType}</span>
      </div>

      {/* Config summary */}
      {showConfig && (
        <div className="px-3 py-1.5 text-xs text-fg-muted space-y-0.5">
          {Object.entries(data.config).map(([key, value]) => {
            if (key === "breakpoint") return null;

            if (Array.isArray(value)) {
              if (value.length === 0) return null;
              // Object lists (match_composite strategies): summarise by type
              // instead of rendering "[object Object]".
              if (value[0] && typeof value[0] === "object") {
                const kinds = value
                  .map((v) => (v as { type?: string }).type ?? "strategy")
                  .join(", ");
                return (
                  <div key={key} className="text-fg font-medium">
                    {value.length} {key.replace(/_/g, " ")}: {kinds}
                  </div>
                );
              }
              const items = value
                .map((v) => {
                  if (typeof v === "string") {
                    return v
                      .replace(/^search_/, "")
                      .replace(/_/g, " ")
                      .split(" ")
                      .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
                      .join(" ");
                  }
                  return String(v);
                })
                .join(", ");
              return (
                <div key={key} className="text-fg font-medium">
                  ✓ {items}
                </div>
              );
            }

            if (typeof value === "boolean") {
              if (!value) return null;
              return <div key={key}>{key.replace(/_/g, " ")}: ✓</div>;
            }

            if (typeof value === "number") {
              return (
                <div key={key}>
                  {key.replace(/_/g, " ")}: {value}
                </div>
              );
            }

            if (typeof value === "string" && value) {
              const display = value.length > 20 ? `${value.slice(0, 20)}...` : value;
              return (
                <div key={key}>
                  {key.replace(/_/g, " ")}: "{display}"
                </div>
              );
            }

            if (typeof value === "object" && value !== null) {
              return null;
            }

            return null;
          })}
        </div>
      )}
    </div>
  );
}

const nodeStyle = "px-3 py-2 text-xs";

// Input handles
function InputHandle({ id, label, type }: { id: string; label: string; type: PortType }) {
  return (
    <Handle
      type="target"
      position={Position.Left}
      id={id}
      title={`${label} (${type})`}
      className="h-2.5 w-2.5 border-2 border-bg-surface"
      style={{
        backgroundColor: graphColor(
          tokenOr(PORT_TOKENS, type, PORT_TOKENS.any),
          "hsl(var(--fg-subtle))",
        ),
      }}
    />
  );
}

// Output handles
function OutputHandle({ id, label, type }: { id: string; label: string; type: PortType }) {
  return (
    <Handle
      type="source"
      position={Position.Right}
      id={id}
      title={`${label} (${type})`}
      className="h-2.5 w-2.5 border-2 border-bg-surface"
      style={{
        backgroundColor: graphColor(
          tokenOr(PORT_TOKENS, type, PORT_TOKENS.any),
          "hsl(var(--fg-subtle))",
        ),
      }}
    />
  );
}

// ─── Track Source ────────────────────────
export const TrackSourceNode = memo(({ selected }: RuleNodeProps) => {
  return (
    <div
      className={`min-w-36 rounded-lg border-2 bg-bg-surface shadow-sm ${selected ? "border-accent-500 ring-2 ring-accent-500" : "border-border"}`}
    >
      <div className="flex items-center gap-1.5 rounded-t-md bg-accent-500 px-3 py-2 text-xs font-semibold text-accent-fg">
        <span>♫</span>
        <span>Track Source</span>
      </div>
      <OutputHandle id="out" label="Track" type="track" />
    </div>
  );
});

// ─── Constant ────────────────────────────
export const ConstantNode = memo(({ data, selected }: RuleNodeProps) => {
  const value = (data.config?.value as string) || "";
  return (
    <div
      className={`min-w-36 rounded-lg border-2 bg-bg-surface shadow-sm ${selected ? "border-accent-500 ring-2 ring-accent-500" : "border-border"}`}
    >
      <div className="rounded-t-md bg-accent-600 px-3 py-1.5 text-xs font-semibold text-accent-fg">
        Constant
      </div>
      <div className="px-3 py-1.5 font-mono text-xs text-fg-muted">
        &quot;{value || "..."}&quot;
      </div>
      <OutputHandle id="out" label="Value" type="any" />
    </div>
  );
});

// ─── Match Output ─────────────────────────
export const MatchOutputNode = memo(({ selected }: RuleNodeProps) => {
  return (
    <div
      className={`min-w-36 rounded-lg border-2 bg-bg-surface shadow-sm ${selected ? "border-success-500 ring-2 ring-success-500" : "border-border"}`}
    >
      <div className="flex items-center gap-1.5 rounded-t-md bg-success-500 px-3 py-2 text-xs font-semibold text-fg-on-accent">
        <span>✓</span>
        <span>Match Output</span>
      </div>
      <InputHandle id="in" label="Match Data" type="any" />
    </div>
  );
});

// ─── Generic Node ────────────────────────
function GenericNodeComponent({ data, selected }: RuleNodeProps) {
  const def = getNodeDef(data.nodeType);
  if (!def) return <div className={nodeStyle}>Unknown: {data.nodeType}</div>;

  return (
    <div>
      <BaseNode data={data} selected={selected} />
      <div className="flex flex-col gap-1 mt-1">
        {def.inputs.map((port) => (
          <div key={port.id} className={nodeStyle}>
            <InputHandle id={port.id} label={port.label} type={port.type} />
          </div>
        ))}
        {def.outputs.map((port) => (
          <div key={port.id} className={nodeStyle}>
            <OutputHandle id={port.id} label={port.label} type={port.type} />
          </div>
        ))}
      </div>
    </div>
  );
}

// ─── Node Types Map ──────────────────────
// Keys are exactly the backend-registered types (nodeTypes.snapshot.json,
// guarded by nodeTypes.test.ts). The old phantom entries (string_op,
// compare, pick_best, sort_by_score) are gone; compare's role is covered by
// the real match_fuzzy / match_album / match_composite types.
export const NODE_COMPONENTS = {
  track_source: TrackSourceNode,
  constant: ConstantNode,
  match_output: MatchOutputNode,
  transform: GenericNodeComponent,
  logic_op: GenericNodeComponent,
  search: GenericNodeComponent,
  plex_search: GenericNodeComponent,
  match_fuzzy: GenericNodeComponent,
  match_album: GenericNodeComponent,
  match_composite: GenericNodeComponent,
  similarity: GenericNodeComponent,
  threshold: GenericNodeComponent,
  filter: GenericNodeComponent,
} as const;
