import { Button } from "@ui";
import type { Edge } from "@xyflow/react";

interface EdgeInspectorProps {
  edge: Edge;
  onDelete: () => void;
}

/** Inspector shown while an edge (connection) is selected. */
export function EdgeInspector({ edge, onDelete }: EdgeInspectorProps) {
  return (
    <div className="w-72 bg-bg-muted border-l border-border p-4 flex-shrink-0">
      <div className="text-xs text-fg-subtle uppercase tracking-wider mb-3">Connection</div>
      <div className="text-xs text-fg-muted mb-4 space-y-1">
        <p>
          <span className="text-fg-subtle">From:</span> {edge.source}
        </p>
        <p>
          <span className="text-fg-subtle">To:</span> {edge.target}
        </p>
      </div>
      <Button variant="danger" size="sm" onClick={onDelete}>
        Disconnect
      </Button>
    </div>
  );
}
