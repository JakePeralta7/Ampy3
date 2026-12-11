import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import {
  isDirtyingEdgeChanges,
  isDirtyingNodeChanges,
  useUnsavedChangesGuard,
} from "./useUnsavedChangesGuard";

describe("useUnsavedChangesGuard", () => {
  it("navigates immediately when clean, and asks first when dirty", () => {
    const onConfirmDiscard = vi.fn();
    const { result, rerender } = renderHook(
      ({ dirty }: { dirty: boolean }) => useUnsavedChangesGuard(dirty, onConfirmDiscard),
      { initialProps: { dirty: false } },
    );

    act(() => result.current.requestBack());
    expect(onConfirmDiscard).toHaveBeenCalledTimes(1);
    expect(result.current.showConfirm).toBe(false);

    rerender({ dirty: true });
    act(() => result.current.requestBack());
    expect(onConfirmDiscard).toHaveBeenCalledTimes(1);
    expect(result.current.showConfirm).toBe(true);

    act(() => result.current.cancelDiscard());
    expect(result.current.showConfirm).toBe(false);

    act(() => result.current.requestBack());
    act(() => result.current.confirmDiscard());
    expect(result.current.showConfirm).toBe(false);
    expect(onConfirmDiscard).toHaveBeenCalledTimes(2);
  });

  it("warns on beforeunload only while dirty", () => {
    const { result, rerender, unmount } = renderHook(
      ({ dirty }: { dirty: boolean }) => useUnsavedChangesGuard(dirty, vi.fn()),
      { initialProps: { dirty: false } },
    );
    void result;

    const cleanEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(cleanEvent);
    expect(cleanEvent.defaultPrevented).toBe(false);

    rerender({ dirty: true });
    const dirtyEvent = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(dirtyEvent);
    expect(dirtyEvent.defaultPrevented).toBe(true);

    unmount();
    const afterUnmount = new Event("beforeunload", { cancelable: true });
    window.dispatchEvent(afterUnmount);
    expect(afterUnmount.defaultPrevented).toBe(false);
  });

  it("re-pushes history and asks to confirm on browser-back while dirty", () => {
    const pushState = vi.spyOn(window.history, "pushState");
    const { result, rerender } = renderHook(
      ({ dirty }: { dirty: boolean }) => useUnsavedChangesGuard(dirty, vi.fn()),
      { initialProps: { dirty: false } },
    );

    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current.showConfirm).toBe(false);
    expect(pushState).not.toHaveBeenCalled();

    rerender({ dirty: true });
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(result.current.showConfirm).toBe(true);
    expect(pushState).toHaveBeenCalled();
    pushState.mockRestore();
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
