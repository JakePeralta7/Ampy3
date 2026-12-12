import type { MatchRuleCanvas } from "../../api/rules";
import { NODE_TYPE_DEFS } from "./nodeTypes";

/** YAML-safe mapping key: bare for simple ids, JSON-quoted otherwise. */
function yamlKey(key: string): string {
  return /^[A-Za-z0-9_-]+$/.test(key) ? key : JSON.stringify(key);
}

/**
 * Serialise a rule canvas to the backend YAML shape.
 *
 * Mirrors the Python backend's ``canvas_to_yaml`` semantics: positions are
 * never stored, config values are emitted as JSON (valid YAML flow style),
 * and edge handles are omitted when they carry the default value. A node's
 * ``label`` is emitted only when it differs from the type's default label,
 * so untouched nodes keep the tidy un-labelled YAML the backend ships.
 */
export function canvasToYaml(
  ruleName: string,
  canvas: MatchRuleCanvas,
  description?: string | null,
): string {
  const lines: string[] = [];
  lines.push(`name: ${JSON.stringify(ruleName)}`);
  if (description) {
    lines.push(`description: ${JSON.stringify(description)}`);
  }
  lines.push("nodes:");

  for (const node of canvas.nodes) {
    lines.push(`  ${yamlKey(node.id)}:`);
    lines.push(`    type: ${node.type}`);
    const defaultLabel = NODE_TYPE_DEFS[node.type]?.label;
    if (node.label && node.label !== defaultLabel) {
      lines.push(`    label: ${JSON.stringify(node.label)}`);
    }
    const config = node.config;
    if (config && Object.keys(config).length > 0) {
      lines.push("    config:");
      for (const [k, v] of Object.entries(config)) {
        lines.push(`      ${yamlKey(k)}: ${JSON.stringify(v)}`);
      }
    }
  }

  lines.push("edges:");
  for (const edge of canvas.edges) {
    const sh = edge.sourceHandle ?? "out";
    const th = edge.targetHandle ?? "in";
    lines.push(`  - from: ${yamlKey(edge.source)}`);
    lines.push(`    to: ${yamlKey(edge.target)}`);
    if (sh !== "out") lines.push(`    source_handle: ${sh}`);
    if (th !== "in") lines.push(`    target_handle: ${th}`);
  }

  return `${lines.join("\n")}\n`;
}
