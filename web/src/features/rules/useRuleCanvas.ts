/**
 * State machine for the rule program canvas: ReactFlow nodes/edges, selection,
 * panel visibility, dirty tracking, drop/connect/edit handlers, tidy-up layout
 * and persistence back to the rule page.
 */

import { graphColor } from "@ui";
import {
  addEdge,
  type Connection,
  type Edge,
  type Node,
  type NodeTypes,
  type ReactFlowInstance,
  useEdgesState,
  useNodesState,
  useReactFlow,
} from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MatchRuleCanvas, MatchRuleEdge, MatchRuleNode } from "../../api/rules";
import { NODE_COMPONENTS } from "./NodeComponents";
import { genericNodeDef, NODE_TYPE_DEFS, type NodeTypeDef } from "./nodeTypes";
import { useNodeTypes } from "./useNodeTypes";
import { isDirtyingEdgeChanges, isDirtyingNodeChanges } from "./useUnsavedChangesGuard";

// Layout constants — must match backend layout.py
const H_SPACING = 220;
const V_SPACING = 120;
const MARGIN_X = 80;
const MARGIN_Y = 80;

function computeAutoLayout(nodes: Node[], edges: Edge[]): Map<string, { x: number; y: number }> {
  const nodeIds = nodes.map((n) => n.id);
  const children: Map<string, string[]> = new Map(nodeIds.map((id) => [id, []]));
  const inDegree: Map<string, number> = new Map(nodeIds.map((id) => [id, 0]));

  for (const edge of edges) {
    children.get(edge.source)?.push(edge.target);
    inDegree.set(edge.target, (inDegree.get(edge.target) ?? 0) + 1);
  }

  // BFS layer assignment
  const layer: Map<string, number> = new Map();
  const queue: string[] = [];

  for (const id of nodeIds) {
    if ((inDegree.get(id) ?? 0) === 0) {
      layer.set(id, 0);
      queue.push(id);
    }
  }
  if (queue.length === 0) {
    for (const id of nodeIds) {
      layer.set(id, 0);
      queue.push(id);
    }
  }

  let qi = 0;
  while (qi < queue.length) {
    const cur = queue[qi++];
    const curLayer = layer.get(cur) ?? 0;
    for (const child of children.get(cur) ?? []) {
      const newLayer = curLayer + 1;
      if (!layer.has(child) || (layer.get(child) ?? 0) < newLayer) {
        layer.set(child, newLayer);
        queue.push(child);
      }
    }
  }
  for (const id of nodeIds) {
    if (!layer.has(id)) layer.set(id, 0);
  }

  // Group by layer (in original node order)
  const layers: Map<number, string[]> = new Map();
  for (const id of nodeIds) {
    const l = layer.get(id) ?? 0;
    if (!layers.has(l)) layers.set(l, []);
    layers.get(l)?.push(id);
  }

  // Assign pixel positions
  const positions: Map<string, { x: number; y: number }> = new Map();
  for (const [layerIdx, layerNodes] of layers) {
    for (let ni = 0; ni < layerNodes.length; ni++) {
      positions.set(layerNodes[ni], {
        x: MARGIN_X + layerIdx * H_SPACING,
        y: MARGIN_Y + ni * V_SPACING,
      });
    }
  }
  return positions;
}

function generateNodeId(existingIds: Set<string> = new Set()): string {
  let counter = 0;
  let id: string;
  do {
    counter++;
    id = `n_${counter}`;
  } while (existingIds.has(id));
  return id;
}

function reactFlowNodeFromRule(n: MatchRuleNode): Node {
  return {
    id: n.id,
    type: n.type,
    position: n.position,
    data: {
      label:
        n.label ||
        (n.config?.label as string) ||
        NODE_TYPE_DEFS[n.type]?.label ||
        genericNodeDef(n.type).label,
      nodeType: n.type,
      config: n.config || {},
    },
  };
}

function ruleNodeFromReactFlow(n: Node): MatchRuleNode {
  return {
    id: n.id,
    type: n.type || "",
    position: { x: n.position.x, y: n.position.y },
    label: (n.data?.label as string) || undefined,
    config: (n.data?.config as Record<string, unknown>) || {},
  };
}

function canvasEdgeStyle() {
  return {
    strokeWidth: 1.5,
    stroke: graphColor("--graph-canvas-edge", "hsl(var(--accent-500))"),
  };
}

function reactFlowEdgeFromRule(e: MatchRuleEdge): Edge {
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle,
    targetHandle: e.targetHandle,
    animated: true,
    style: canvasEdgeStyle(),
  };
}

function ruleEdgeFromReactFlow(e: Edge): MatchRuleEdge {
  return {
    id: e.id,
    source: e.source,
    target: e.target,
    sourceHandle: e.sourceHandle ?? undefined,
    targetHandle: e.targetHandle ?? undefined,
  };
}

interface UseRuleCanvasArgs {
  canvas: MatchRuleCanvas;
  onCanvasChange: (canvas: MatchRuleCanvas) => void;
  onSave: (canvas: MatchRuleCanvas) => void;
  onNameChange: (name: string) => void;
  isDefault: boolean;
  /** Notified synchronously when canvas edits make the canvas dirty. */
  onDirtyChange?: (dirty: boolean) => void;
  /**
   * Version of the server canvas (rule id + updated_at). When it changes —
   * e.g. the echo of a successful save — ReactFlow state is re-synced from
   * the server canvas and the dirty flag clears.
   */
  serverCanvasKey?: string;
}

export function useRuleCanvas({
  canvas,
  onCanvasChange,
  onSave,
  onNameChange,
  isDefault,
  onDirtyChange,
  serverCanvasKey,
}: UseRuleCanvasArgs) {
  const reactFlowWrapper = useRef<HTMLDivElement>(null);
  const [rfInstance, setRfInstance] = useState<ReactFlowInstance | null>(null);
  const { fitView } = useReactFlow();

  const initialNodes = useMemo(() => canvas.nodes.map(reactFlowNodeFromRule), [canvas.nodes]);
  const initialEdges = useMemo(() => canvas.edges.map(reactFlowEdgeFromRule), [canvas.edges]);

  const [nodes, setNodes, onNodesChange] = useNodesState(initialNodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(initialEdges);
  const [selectedNode, setSelectedNode] = useState<string | null>(null);
  const [selectedEdge, setSelectedEdge] = useState<Edge | null>(null);
  const [nodeName, setNodeName] = useState("");
  const [hasBreakpoint, setHasBreakpoint] = useState(false);
  const [showNodePalette, setShowNodePalette] = useState(true);
  const [showInspector, setShowInspector] = useState(true);
  // Dirty state is owned by the page (it feeds the router blocker); this ref
  // tracks the clean/dirty transition for clear notifications.
  const dirtyRef = useRef(false);

  const {
    defs: registryDefs,
    types: registryTypes,
    loading: registryLoading,
    error: registryError,
    refresh: refreshNodeTypes,
  } = useNodeTypes();

  const resolveDef = useCallback(
    (type: string): NodeTypeDef =>
      registryDefs[type] ?? NODE_TYPE_DEFS[type] ?? genericNodeDef(type),
    [registryDefs],
  );

  const markDirty = useCallback(() => {
    dirtyRef.current = true;
    // Notify on *every* edit, not just the clean→dirty transition: the page
    // bumps its edit generation per notification to detect edits made while
    // a save is in flight (canvas drags stream many changes).
    onDirtyChange?.(true);
  }, [onDirtyChange]);

  const clearDirty = useCallback(() => {
    if (dirtyRef.current) {
      dirtyRef.current = false;
      onDirtyChange?.(false);
    }
  }, [onDirtyChange]);

  // Re-sync ReactFlow state when the server canvas version changes (the echo
  // of a successful save carries a new updated_at). Polls that only refresh
  // metadata keep the same key, so in-progress edits are never overwritten;
  // the parent also preserves updated_at while dirty.
  const lastSyncedKeyRef = useRef(serverCanvasKey);
  useEffect(() => {
    if (serverCanvasKey === undefined || serverCanvasKey === lastSyncedKeyRef.current) return;
    lastSyncedKeyRef.current = serverCanvasKey;
    setNodes(initialNodes);
    setEdges(initialEdges);
    setSelectedNode(null);
    setSelectedEdge(null);
    setNodeName("");
    clearDirty();
  }, [serverCanvasKey, initialNodes, initialEdges, setNodes, setEdges, clearDirty]);

  const handleNodesChange = useCallback(
    (changes: Parameters<typeof onNodesChange>[0]) => {
      onNodesChange(changes);
      if (isDirtyingNodeChanges(changes)) markDirty();
    },
    [onNodesChange, markDirty],
  );

  const handleEdgesChange = useCallback(
    (changes: Parameters<typeof onEdgesChange>[0]) => {
      onEdgesChange(changes);
      if (isDirtyingEdgeChanges(changes)) markDirty();
    },
    [onEdgesChange, markDirty],
  );

  const nodeTypes = useMemo<NodeTypes>(() => NODE_COMPONENTS, []);

  // No minimap DOM mutation: styling comes from shared graph tokens.

  // Keyboard shortcuts for toggling panels (Ctrl+Alt+L for left, Ctrl+Alt+R for right)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (
        e.target instanceof HTMLInputElement ||
        e.target instanceof HTMLTextAreaElement ||
        e.target instanceof HTMLSelectElement
      )
        return;
      if ((e.ctrlKey || e.metaKey) && e.altKey) {
        if (e.key === "l" || e.key === "L") {
          e.preventDefault();
          setShowNodePalette((prev) => !prev);
        } else if (e.key === "r" || e.key === "R") {
          e.preventDefault();
          setShowInspector((prev) => !prev);
        }
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const onConnect = useCallback(
    (connection: Connection) => {
      if (!connection.source || !connection.target) return;
      setEdges((eds) => {
        const newEdge: Edge = {
          id: `e_${connection.source}_${connection.sourceHandle || "out"}_${connection.target}_${connection.targetHandle || "in"}`,
          source: connection.source,
          target: connection.target,
          sourceHandle: connection.sourceHandle || "out",
          targetHandle: connection.targetHandle || "in",
          animated: true,
          style: canvasEdgeStyle(),
        };
        return addEdge(newEdge, eds);
      });
      markDirty();
    },
    [setEdges, markDirty],
  );

  const onDragOver = useCallback((event: React.DragEvent) => {
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
  }, []);

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      if (isDefault) return; // read-only
      const type = event.dataTransfer.getData("application/reactflow");
      const def = type ? registryDefs[type] : undefined;
      if (!type || !def) return;

      const screenPos = rfInstance?.screenToFlowPosition({
        x: event.clientX,
        y: event.clientY,
      });
      if (!screenPos) return;
      setNodes((nds) => {
        const existingIds = new Set(nds.map((n) => n.id));
        let position = screenPos;
        const nodeWidth = 160;
        const nodeHeight = 100;
        let offset = 0;
        while (offset < 10) {
          const testPos = { x: position.x + offset * 20, y: position.y + offset * 20 };
          const overlaps = nds.some(
            (n) =>
              Math.abs(n.position.x - testPos.x) < nodeWidth + 40 &&
              Math.abs(n.position.y - testPos.y) < nodeHeight + 40,
          );
          if (!overlaps) {
            position = testPos;
            break;
          }
          offset++;
        }

        const newNode: Node = {
          id: generateNodeId(existingIds),
          type,
          position,
          data: {
            label: def?.label || type,
            nodeType: type,
            config: def ? { ...def.defaultConfig } : {},
          },
        };
        return nds.concat(newNode);
      });
      markDirty();
    },
    [rfInstance, setNodes, isDefault, registryDefs, markDirty],
  );

  /** Apply automatic tidy-up layout to current nodes/edges. */
  const handleTidyUp = useCallback(() => {
    const positions = computeAutoLayout(nodes, edges);
    setNodes((nds) =>
      nds.map((n) => {
        const pos = positions.get(n.id);
        return pos ? { ...n, position: pos } : n;
      }),
    );
    // Fit view after layout settles
    setTimeout(() => fitView({ padding: 0.15, duration: 300 }), 50);
    markDirty();
  }, [nodes, edges, setNodes, fitView, markDirty]);

  const onNodeClick = useCallback((_: React.MouseEvent, node: Node) => {
    setSelectedNode(node.id);
    setSelectedEdge(null);
    setNodeName((node.data?.label as string) || "");
    setHasBreakpoint(!!(node.data?.config as Record<string, unknown>)?.breakpoint);
  }, []);

  const onEdgeClick = useCallback((_: React.MouseEvent, edge: Edge) => {
    setSelectedEdge(edge);
    setSelectedNode(null);
  }, []);

  const handleDeleteEdge = useCallback(() => {
    if (!selectedEdge) return;
    setEdges((eds) => eds.filter((e) => e.id !== selectedEdge.id));
    setSelectedEdge(null);
    markDirty();
  }, [selectedEdge, setEdges, markDirty]);

  const onPaneClick = useCallback(() => {
    setSelectedNode(null);
    setSelectedEdge(null);
  }, []);

  const handleNodeNameChange = useCallback(
    (name: string) => {
      setNodeName(name);
      setNodes((nds) =>
        nds.map((n) => (n.id === selectedNode ? { ...n, data: { ...n.data, label: name } } : n)),
      );
      markDirty();
    },
    [selectedNode, setNodes, markDirty],
  );

  const handleConfigChange = useCallback(
    (newConfig: Record<string, unknown>) => {
      setNodes((nds) =>
        nds.map((n) =>
          n.id === selectedNode ? { ...n, data: { ...n.data, config: newConfig } } : n,
        ),
      );
      markDirty();
    },
    [selectedNode, setNodes, markDirty],
  );

  const handleBreakpointToggle = useCallback(() => {
    const next = !hasBreakpoint;
    setHasBreakpoint(next);
    setNodes((nds) =>
      nds.map((n) =>
        n.id === selectedNode
          ? {
              ...n,
              data: {
                ...n.data,
                config: {
                  ...((n.data?.config as Record<string, unknown>) || {}),
                  breakpoint: next,
                },
              },
            }
          : n,
      ),
    );
    markDirty();
  }, [selectedNode, hasBreakpoint, setNodes, markDirty]);

  const handleDeleteNode = useCallback(() => {
    if (!selectedNode) return;
    setNodes((nds) => nds.filter((n) => n.id !== selectedNode));
    setEdges((eds) => eds.filter((e) => e.source !== selectedNode && e.target !== selectedNode));
    setSelectedNode(null);
    markDirty();
  }, [selectedNode, setNodes, setEdges, markDirty]);

  const handleAddNode = useCallback(
    (type: string) => {
      if (!rfInstance) return;
      const def = resolveDef(type);
      const center = rfInstance.screenToFlowPosition({
        x: document.documentElement.clientWidth / 2,
        y: document.documentElement.clientHeight / 3,
      });
      setNodes((nds) => {
        const existingIds = new Set(nds.map((n) => n.id));
        const newNode: Node = {
          id: generateNodeId(existingIds),
          type,
          position: center,
          data: {
            label: def?.label || type,
            nodeType: type,
            config: def ? { ...def.defaultConfig } : {},
          },
        };
        return nds.concat(newNode);
      });
      markDirty();
    },
    [rfInstance, setNodes, resolveDef, markDirty],
  );

  const handleRuleNameChange = useCallback(
    (name: string) => {
      markDirty();
      onNameChange(name);
    },
    [markDirty, onNameChange],
  );

  const persistCanvas = useCallback(() => {
    const rfNodes = nodes.map(ruleNodeFromReactFlow);
    const rfEdges = edges.map(ruleEdgeFromReactFlow);
    const canvasData = { nodes: rfNodes, edges: rfEdges };
    onCanvasChange(canvasData);
    onSave(canvasData);
  }, [nodes, edges, onCanvasChange, onSave]);

  const selectedNodeType = selectedNode
    ? (nodes.find((n) => n.id === selectedNode)?.type ?? null)
    : null;
  const selectedNodeConfig = selectedNode
    ? (nodes.find((n) => n.id === selectedNode)?.data?.config as Record<string, unknown>) || {}
    : {};

  return {
    reactFlowWrapper,
    rfInstance,
    setRfInstance,
    nodes,
    edges,
    nodeTypes,
    selectedNode,
    selectedEdge,
    nodeName,
    hasBreakpoint,
    showNodePalette,
    showInspector,
    setShowNodePalette,
    setShowInspector,
    registryDefs,
    registryTypes,
    registryLoading,
    registryError,
    refreshNodeTypes,
    resolveDef,
    handleNodesChange,
    handleEdgesChange,
    onConnect,
    onDragOver,
    onDrop,
    handleTidyUp,
    onNodeClick,
    onEdgeClick,
    handleDeleteEdge,
    onPaneClick,
    handleNodeNameChange,
    handleConfigChange,
    handleBreakpointToggle,
    handleDeleteNode,
    handleAddNode,
    handleRuleNameChange,
    persistCanvas,
    selectedNodeType,
    selectedNodeConfig,
  };
}

export type RuleCanvasState = ReturnType<typeof useRuleCanvas>;
