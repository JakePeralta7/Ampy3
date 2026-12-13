import { Button, graphColor } from "@ui";
import { RefreshCw } from "lucide-react";
import { useCallback, useMemo } from "react";
import { ESSENTIAL_NODES, NODE_TYPE_DEFS, type NodeTypeDef } from "./nodeTypes";

interface NodePaletteProps {
  onAddNode: (type: string) => void;
  /** Registry definitions (backend-driven when available). */
  nodeDefs?: Record<string, NodeTypeDef>;
  /** Backend-registered types; when set, only these are offered. */
  types?: string[] | null;
  loading?: boolean;
  error?: string | null;
  onRefresh?: () => void;
}

export function NodePalette({
  onAddNode,
  nodeDefs,
  types,
  loading = false,
  error = null,
  onRefresh,
}: NodePaletteProps) {
  const handleDragStart = useCallback((e: React.DragEvent, type: string) => {
    e.dataTransfer.setData("application/reactflow", type);
    e.dataTransfer.effectAllowed = "move";
  }, []);

  const nodes = useMemo(() => {
    const defs = nodeDefs ?? NODE_TYPE_DEFS;
    const available = (types ?? Object.keys(defs))
      .map((type) => defs[type])
      .filter((def): def is NodeTypeDef => def !== undefined);
    // Essential types first (in registry order), then the rest by label.
    const essential = available.filter((def) => ESSENTIAL_NODES.has(def.type));
    const rest = available
      .filter((def) => !ESSENTIAL_NODES.has(def.type))
      .sort((a, b) => a.label.localeCompare(b.label));
    return [...essential, ...rest];
  }, [nodeDefs, types]);

  return (
    <div className="w-56 bg-bg-muted border-r border-border overflow-y-auto flex-shrink-0">
      <div className="p-3 text-xs font-semibold text-fg-muted uppercase tracking-wider">Nodes</div>

      {error && (
        <div className="mx-2 mb-3 rounded-sm border border-danger-500/30 bg-danger-500/10 p-2">
          <p className="mb-2 text-xs text-danger-500">
            Could not load node types from the server. Showing the built-in list.
          </p>
          {onRefresh && (
            <Button
              variant="secondary"
              size="xs"
              icon={<RefreshCw size={12} />}
              onClick={onRefresh}
              disabled={loading}
            >
              Retry
            </Button>
          )}
        </div>
      )}

      <div className="mb-3">
        <div className="space-y-0.5 px-2">
          {nodes.map((node) => (
            <button
              type="button"
              key={node.type}
              draggable
              onDragStart={(e) => handleDragStart(e, node.type)}
              onClick={() => onAddNode(node.type)}
              className="w-full text-left px-2 py-1.5 rounded-sm text-xs flex items-center gap-2 hover:bg-accent-50 dark:hover:bg-accent-100 transition-colors duration-fast cursor-grab active:cursor-grabbing focus-ring"
            >
              <span
                className="h-2 w-2 shrink-0 rounded-full"
                style={{ backgroundColor: graphColor(node.colorToken, "hsl(var(--accent-500))") }}
              />
              <span className="text-fg-muted truncate font-medium">{node.label}</span>
            </button>
          ))}
          {loading && nodes.length === 0 && (
            <p className="px-2 py-1.5 text-xs text-fg-subtle">Loading node types…</p>
          )}
        </div>
      </div>
    </div>
  );
}
