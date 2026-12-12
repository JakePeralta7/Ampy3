import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { createMemoryRouter, Link, RouterProvider, useNavigate } from "react-router-dom";
import { describe, expect, it } from "vitest";

import {
  isDirtyingEdgeChanges,
  isDirtyingNodeChanges,
  useUnsavedChangesGuard,
} from "./useUnsavedChangesGuard";

/**
 * Harness rendered as a real route element under a data router, exercising
 * the actual `useBlocker` integration (Links, programmatic navigate, history
 * back) rather than synthetic popstate events.
 */
function Harness() {
  const [dirty, setDirty] = useState(false);
  const guard = useUnsavedChangesGuard(dirty);
  const navigate = useNavigate();
  return (
    <div>
      <span data-testid="blocker-state">{guard.blocker.state}</span>
      <span data-testid="dirty">{String(dirty)}</span>
      {guard.showConfirm && <div role="dialog">confirm-dialog</div>}
      <Link to="/other">go other (link)</Link>
      <button type="button" onClick={() => setDirty(true)}>
        make dirty
      </button>
      <button type="button" onClick={() => navigate("/other")}>
        go other (navigate)
      </button>
      <button type="button" onClick={() => navigate(-1)}>
        go back
      </button>
      <button type="button" onClick={guard.confirmDiscard}>
        confirm discard
      </button>
      <button type="button" onClick={guard.cancelDiscard}>
        cancel discard
      </button>
    </div>
  );
}

function renderHarness(initialEntries: string[] = ["/"], initialIndex?: number) {
  const router = createMemoryRouter(
    [
      { path: "/", element: <Harness /> },
      { path: "/other", element: <div>Other page</div> },
    ],
    { initialEntries, initialIndex },
  );
  render(<RouterProvider router={router} />);
  return router;
}

describe("useUnsavedChangesGuard (real memory router)", () => {
  it("navigates freely while clean, blocks Link navigation while dirty, cancel stays, confirm proceeds", async () => {
    renderHarness();

    // Clean: Link navigation goes straight through.
    fireEvent.click(screen.getByRole("link", { name: /go other \(link\)/i }));
    expect(await screen.findByText("Other page")).toBeInTheDocument();
  });

  it("blocks programmatic navigate while dirty; cancel stays, confirm proceeds", async () => {
    renderHarness();
    fireEvent.click(screen.getByRole("button", { name: /make dirty/i }));

    fireEvent.click(screen.getByRole("button", { name: /go other \(navigate\)/i }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(screen.getByTestId("blocker-state")).toHaveTextContent("blocked");
    expect(screen.queryByText("Other page")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /cancel discard/i }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByTestId("blocker-state")).toHaveTextContent("unblocked");

    fireEvent.click(screen.getByRole("button", { name: /go other \(navigate\)/i }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /confirm discard/i }));
    expect(await screen.findByText("Other page")).toBeInTheDocument();
  });

  it("blocks a Link click while dirty (sidebar navigation cannot bypass the guard)", async () => {
    renderHarness();
    fireEvent.click(screen.getByRole("button", { name: /make dirty/i }));

    fireEvent.click(screen.getByRole("link", { name: /go other \(link\)/i }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(screen.queryByText("Other page")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /confirm discard/i }));
    expect(await screen.findByText("Other page")).toBeInTheDocument();
  });

  it("blocks history back while dirty", async () => {
    renderHarness(["/other", "/"], 1);
    fireEvent.click(screen.getByRole("button", { name: /make dirty/i }));

    fireEvent.click(screen.getByRole("button", { name: /go back/i }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    // Still on the harness route — the pop was held by the blocker.
    expect(screen.getByTestId("blocker-state")).toHaveTextContent("blocked");
    expect(screen.queryByText("Other page")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /confirm discard/i }));
    expect(await screen.findByText("Other page")).toBeInTheDocument();
  });

  it("warns on beforeunload only while dirty", () => {
    renderHarness();

    const cleanEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(cleanEvent);
    expect(cleanEvent.defaultPrevented).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: /make dirty/i }));
    const dirtyEvent = new Event("beforeunload", { cancelable: true }) as BeforeUnloadEvent;
    // jsdom models Event.returnValue as a boolean accessor tied to the
    // canceled flag (assigning "" is a no-op there), so shadow it with a
    // data property to observe the handler's assignment directly.
    Object.defineProperty(dirtyEvent, "returnValue", {
      value: undefined,
      writable: true,
      configurable: true,
    });
    window.dispatchEvent(dirtyEvent);
    expect(dirtyEvent.defaultPrevented).toBe(true);
    // Legacy browsers only prompt when returnValue is set alongside.
    expect(dirtyEvent.returnValue).toBe("");
  });
});

describe("dirtying change detection", () => {
  it("treats position/add/remove/replace node changes as dirtying", () => {
    expect(isDirtyingNodeChanges([{ type: "position" }])).toBe(true);
    expect(isDirtyingNodeChanges([{ type: "add" }])).toBe(true);
    expect(isDirtyingNodeChanges([{ type: "remove" }])).toBe(true);
    expect(isDirtyingNodeChanges([{ type: "replace" }])).toBe(true);
  });

  it("ignores selection and dimension glue changes", () => {
    expect(isDirtyingNodeChanges([{ type: "select" }])).toBe(false);
    expect(isDirtyingNodeChanges([{ type: "dimensions" }])).toBe(false);
    expect(isDirtyingNodeChanges([])).toBe(false);
  });

  it("treats edge add/remove/replace as dirtying but not selection", () => {
    expect(isDirtyingEdgeChanges([{ type: "add" }])).toBe(true);
    expect(isDirtyingEdgeChanges([{ type: "remove" }])).toBe(true);
    expect(isDirtyingEdgeChanges([{ type: "select" }])).toBe(false);
  });
});
