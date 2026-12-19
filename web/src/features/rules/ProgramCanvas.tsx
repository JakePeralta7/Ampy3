import { graphColor } from "@ui";
import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  ReactFlowProvider,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import type { MatchRuleCanvas, MatchRuleEdge, MatchRuleNode } from "../../api/rules";
import { CanvasToolbar } from "./CanvasToolbar";
import { EdgeInspector } from "./EdgeInspector";
import { NodeInspector } from "./NodeInspector";
import { NodePalette } from "./NodePalette";
import { TestPanel } from "./TestPanel";
import { useRuleCanvas } from "./useRuleCanvas";

export type { MatchRuleCanvas, MatchRuleEdge, MatchRuleNode };

interface ProgramCanvasProps {
  ruleId: number | null;
  ruleName: string;
  isDefault: boolean;
  canvas: MatchRuleCanvas;
  onCanvasChange: (canvas: MatchRuleCanvas) => void;
  onNameChange: (name: string) => void;
  onBack: () => void;
  onSave: (canvas: MatchRuleCanvas) => void;
  onClone: () => void;
  saving?: boolean;
  /** Notified synchronously when canvas edits make the canvas dirty. */
  onDirtyChange?: (dirty: boolean) => void;
  /**
   * Version of the server canvas (rule id + updated_at). When it changes —
   * e.g. the echo of a successful save — ReactFlow state is re-synced from
   * the server canvas and the dirty flag clears.
   */
  serverCanvasKey?: string;
}

export function ProgramCanvasInner({
  ruleId,
  canvas,
  onCanvasChange,
  onNameChange,
  onBack,
  onSave,
  onClone,
  saving,
  ruleName,
  isDefault,
  onDirtyChange,
  serverCanvasKey,
}: ProgramCanvasProps) {
  const cv = useRuleCanvas({
    canvas,
    onCanvasChange,
    onSave,
    onNameChange,
    isDefault,
    onDirtyChange,
    serverCanvasKey,
  });

  return (
    <div className="flex flex-col h-full">
      <CanvasToolbar
        ruleName={ruleName}
        isDefault={isDefault}
        saving={saving}
        onBack={onBack}
        onNameChange={cv.handleRuleNameChange}
        onTidyUp={cv.handleTidyUp}
        onTogglePalette={() => cv.setShowNodePalette((prev) => !prev)}
        onToggleInspector={() => cv.setShowInspector((prev) => !prev)}
        onClone={onClone}
        onSave={cv.persistCanvas}
      />

      {/* Body */}
      <div className="flex flex-1 overflow-hidden">
        {/* Left: Node Palette */}
        {cv.showNodePalette && (
          <NodePalette
            onAddNode={isDefault ? () => {} : cv.handleAddNode}
            nodeDefs={cv.registryDefs}
            types={cv.registryTypes}
            loading={cv.registryLoading}
            error={cv.registryError}
            onRefresh={() => void cv.refreshNodeTypes()}
          />
        )}

        {/* Center: Canvas */}
        <div
          ref={cv.reactFlowWrapper}
          role="application"
          aria-label="Rule canvas drop area"
          className="flex-1 relative min-h-0"
          onDrop={cv.onDrop}
          onDragOver={cv.onDragOver}
        >
          <ReactFlow
            nodes={cv.nodes}
            edges={cv.edges}
            onNodesChange={isDefault ? undefined : cv.handleNodesChange}
            onEdgesChange={isDefault ? undefined : cv.handleEdgesChange}
            onConnect={isDefault ? undefined : cv.onConnect}
            onInit={cv.setRfInstance}
            onNodeClick={cv.onNodeClick}
            onEdgeClick={isDefault ? undefined : cv.onEdgeClick}
            onPaneClick={cv.onPaneClick}
            nodeTypes={cv.nodeTypes}
            fitView
            deleteKeyCode={isDefault ? null : ["Backspace", "Delete"]}
            nodesDraggable={!isDefault}
            nodesConnectable={!isDefault}
            connectionLineStyle={{
              stroke: graphColor("--graph-canvas-edge", "hsl(var(--accent-500))"),
              strokeWidth: 2,
            }}
            defaultEdgeOptions={{
              animated: true,
              style: {
                strokeWidth: 1.5,
                stroke: graphColor("--graph-canvas-edge-muted", "hsl(var(--fg-subtle))"),
              },
            }}
          >
            <Controls />
            <Background variant={BackgroundVariant.Dots} gap={20} size={1} />
            <MiniMap
              nodeStrokeColor={graphColor("--bg-inset", "hsl(var(--bg-inset))")}
              nodeColor={graphColor("--fg-subtle", "hsl(var(--fg-subtle))")}
              maskColor="hsl(var(--overlay-scrim) / 0.28)"
              style={{
                width: 150,
                height: 100,
                backgroundColor: "hsl(var(--bg-inset))",
                border: "1px solid hsl(var(--border-default))",
                borderRadius: "var(--token-radius-lg)",
              }}
            />
          </ReactFlow>
        </div>

        {/* Right: Inspector */}
        {cv.showInspector &&
          (cv.selectedEdge && !isDefault ? (
            <EdgeInspector edge={cv.selectedEdge} onDelete={cv.handleDeleteEdge} />
          ) : (
            <NodeInspector
              nodeId={cv.selectedNode}
              nodeType={cv.selectedNodeType}
              nodeDef={cv.selectedNodeType ? cv.resolveDef(cv.selectedNodeType) : undefined}
              nodeName={cv.nodeName}
              config={cv.selectedNodeConfig}
              onNameChange={isDefault ? () => {} : cv.handleNodeNameChange}
              onConfigChange={isDefault ? () => {} : cv.handleConfigChange}
              onDelete={isDefault ? () => {} : cv.handleDeleteNode}
              onBreakpointToggle={isDefault ? () => {} : cv.handleBreakpointToggle}
              hasBreakpoint={cv.hasBreakpoint}
              readOnly={isDefault}
            />
          ))}
      </div>

      {/* Bottom: Test Panel */}
      <TestPanel ruleId={ruleId} />
    </div>
  );
}

export function ProgramCanvas(props: ProgramCanvasProps) {
  return (
    <ReactFlowProvider>
      <ProgramCanvasInner {...props} />
    </ReactFlowProvider>
  );
}
