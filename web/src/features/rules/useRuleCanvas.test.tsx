import { act, renderHook } from "@testing-library/react";
import { type ReactFlowInstance, ReactFlowProvider } from "@xyflow/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { MatchRuleCanvas } from "../../api/rules";
import { NODE_TYPE_DEFS } from "./nodeTypes";
import { useRuleCanvas } from "./useRuleCanvas";

vi.mock("./useNodeTypes", () => ({
  useNodeTypes: () => ({
    defs: NODE_TYPE_DEFS,
    types: Object.keys(NODE_TYPE_DEFS),
    loading: false,
    error: null,
    refresh: vi.fn(async () => {}),
  }),
}));

function wrapper({ children }: { children: ReactNode }) {
  return <ReactFlowProvider>{children}</ReactFlowProvider>;
}

function baseCanvas(): MatchRuleCanvas {
  return {
    nodes: [
      { id: "n_1", type: "source", position: { x: 500, y: 500 }, config: {} },
      { id: "n_2", type: "match_fuzzy", position: { x: 900, y: 500 }, config: {} },
    ],
    edges: [{ id: "e_1", source: "n_1", target: "n_2" }],
  };
}

function renderCanvas({
  canvas = baseCanvas(),
  isDefault = false,
}: {
  canvas?: MatchRuleCanvas;
  isDefault?: boolean;
} = {}) {
  const onCanvasChange = vi.fn();
  const onSave = vi.fn();
  const onNameChange = vi.fn();
  const onDirtyChange = vi.fn();
  const hook = renderHook(
    ({ serverCanvasKey }: { serverCanvasKey?: string }) =>
      useRuleCanvas({
        canvas,
        onCanvasChange,
        onSave,
        onNameChange,
        isDefault,
        onDirtyChange,
        serverCanvasKey,
      }),
    { wrapper, initialProps: {} as { serverCanvasKey?: string } },
  );
  return { ...hook, onCanvasChange, onSave, onNameChange, onDirtyChange };
}

const fakeInstance = {
  screenToFlowPosition: ({ x, y }: { x: number; y: number }) => ({ x, y }),
} as unknown as ReactFlowInstance;

function setInstance(result: { current: ReturnType<typeof useRuleCanvas> }) {
  act(() => result.current.setRfInstance(fakeInstance));
}

describe("useRuleCanvas", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("adds nodes from the palette at the viewport center and marks the canvas dirty", () => {
    const { result, onDirtyChange } = renderCanvas();
    setInstance(result);
    act(() => result.current.handleAddNode("match_fuzzy"));

    expect(result.current.nodes).toHaveLength(3);
    expect(result.current.nodes[2]).toMatchObject({
      id: "n_3",
      type: "match_fuzzy",
      data: { nodeType: "match_fuzzy" },
    });
    expect(onDirtyChange).toHaveBeenCalledWith(true);
  });

  it("connects nodes into a new edge", () => {
    const { result } = renderCanvas();
    act(() =>
      result.current.onConnect({
        source: "n_1",
        target: "n_2",
        sourceHandle: "out",
        targetHandle: "in",
      }),
    );
    expect(result.current.edges).toHaveLength(2);
    expect(result.current.edges[1]).toMatchObject({
      id: "e_n_1_out_n_2_in",
      source: "n_1",
      target: "n_2",
    });
  });

  it("drops registry nodes at the pointer position", () => {
    const { result } = renderCanvas();
    setInstance(result);
    const event = {
      preventDefault: vi.fn(),
      clientX: 10,
      clientY: 20,
      dataTransfer: { getData: () => "match_fuzzy", dropEffect: "" },
    } as unknown as React.DragEvent;

    act(() => result.current.onDrop(event));
    expect(event.preventDefault).toHaveBeenCalled();
    expect(result.current.nodes).toHaveLength(3);
    expect(result.current.nodes[2]?.position).toEqual({ x: 10, y: 20 });
  });

  it("ignores drops for a read-only default rule", () => {
    const { result } = renderCanvas({ isDefault: true });
    setInstance(result);
    const event = {
      preventDefault: vi.fn(),
      clientX: 10,
      clientY: 20,
      dataTransfer: { getData: () => "match_fuzzy", dropEffect: "" },
    } as unknown as React.DragEvent;

    act(() => result.current.onDrop(event));
    expect(result.current.nodes).toHaveLength(2);
  });

  it("selects, renames, reconfigures and toggles a breakpoint on a node", () => {
    const { result, onDirtyChange } = renderCanvas();
    const node = result.current.nodes[0];

    act(() => result.current.onNodeClick({} as React.MouseEvent, node));
    expect(result.current.selectedNode).toBe("n_1");

    act(() => result.current.handleNodeNameChange("Renamed"));
    expect(result.current.nodeName).toBe("Renamed");
    expect(result.current.nodes[0]?.data?.label).toBe("Renamed");

    act(() => result.current.handleConfigChange({ field: "title" }));
    expect(result.current.nodes[0]?.data?.config).toEqual({ field: "title" });

    act(() => result.current.handleBreakpointToggle());
    expect(result.current.hasBreakpoint).toBe(true);
    expect(result.current.nodes[0]?.data?.config).toMatchObject({ breakpoint: true });
    expect(onDirtyChange).toHaveBeenCalled();
  });

  it("deletes the selected node together with its edges", () => {
    const { result } = renderCanvas();
    act(() => result.current.onNodeClick({} as React.MouseEvent, result.current.nodes[0]));
    act(() => result.current.handleDeleteNode());
    expect(result.current.nodes.map((n) => n.id)).toEqual(["n_2"]);
    expect(result.current.edges).toHaveLength(0);
    expect(result.current.selectedNode).toBeNull();
  });

  it("selects and deletes an edge", () => {
    const { result } = renderCanvas();
    act(() => result.current.onEdgeClick({} as React.MouseEvent, result.current.edges[0]));
    expect(result.current.selectedEdge).not.toBeNull();
    act(() => result.current.handleDeleteEdge());
    expect(result.current.edges).toHaveLength(0);
    expect(result.current.selectedEdge).toBeNull();
  });

  it("clears selection on pane click", () => {
    const { result } = renderCanvas();
    act(() => result.current.onNodeClick({} as React.MouseEvent, result.current.nodes[0]));
    act(() => result.current.onPaneClick());
    expect(result.current.selectedNode).toBeNull();
    expect(result.current.selectedEdge).toBeNull();
  });

  it("tidies the layout into layers and keeps the dirty notification", () => {
    vi.useFakeTimers();
    const { result, onDirtyChange } = renderCanvas();
    act(() => result.current.handleTidyUp());
    expect(result.current.nodes[0]?.position).toEqual({ x: 80, y: 80 });
    expect(result.current.nodes[1]?.position).toEqual({ x: 300, y: 80 });
    expect(onDirtyChange).toHaveBeenCalledWith(true);
    act(() => vi.runAllTimers());
  });

  it("toggles the palette and inspector with Ctrl+Alt+L / Ctrl+Alt+R", () => {
    const { result } = renderCanvas();
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "l", ctrlKey: true, altKey: true }));
    });
    expect(result.current.showNodePalette).toBe(false);
    act(() => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "r", ctrlKey: true, altKey: true }));
    });
    expect(result.current.showInspector).toBe(false);
  });

  it("persists the ReactFlow graph back as a rule canvas", () => {
    const { result, onCanvasChange, onSave } = renderCanvas();
    act(() => result.current.persistCanvas());

    const expected = {
      nodes: [
        { id: "n_1", type: "source", position: { x: 500, y: 500 }, label: "Source", config: {} },
        {
          id: "n_2",
          type: "match_fuzzy",
          position: { x: 900, y: 500 },
          label: "Match Fuzzy",
          config: {},
        },
      ],
      edges: [
        {
          id: "e_1",
          source: "n_1",
          target: "n_2",
          sourceHandle: undefined,
          targetHandle: undefined,
        },
      ],
    };
    expect(onCanvasChange).toHaveBeenCalledWith(expected);
    expect(onSave).toHaveBeenCalledWith(expected);
  });

  it("resyncs from the server canvas when its version key changes", () => {
    const { result, rerender, onDirtyChange } = renderCanvas();
    act(() => result.current.onNodeClick({} as React.MouseEvent, result.current.nodes[0]));
    act(() => result.current.handleNodeNameChange("Draft"));

    rerender({ serverCanvasKey: "1:2026-12-19T00:00:00Z" });
    expect(result.current.selectedNode).toBeNull();
    expect(result.current.nodeName).toBe("");
    expect(onDirtyChange).toHaveBeenCalledWith(false);

    rerender({ serverCanvasKey: "1:2026-12-19T00:00:00Z" });
    expect(result.current.nodes[0]?.data?.label).not.toBe("Draft");
  });
});
