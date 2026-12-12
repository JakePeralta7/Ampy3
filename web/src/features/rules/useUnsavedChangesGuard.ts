import { useCallback, useEffect } from "react";
import { useBlocker } from "react-router-dom";

/**
 * Guard against losing unsaved canvas edits during in-app navigation.
 *
 * Uses the data router's `useBlocker`, which intercepts **every** navigation
 * while dirty — sidebar `Link` clicks, browser back/forward, and programmatic
 * `navigate()` alike — because the router itself (not a `popstate` listener
 * racing it) holds the transition. While blocked, render a confirm dialog
 * from `showConfirm`: confirm calls `blocker.proceed()` to complete the
 * pending navigation, cancel calls `blocker.reset()` and stays put.
 *
 * `beforeunload` is handled separately (tab close/reload never reach the
 * router). Requires a data router (`RouterProvider`); calling this under a
 * plain `<BrowserRouter>`/`<MemoryRouter>` throws — that is intentional, so
 * the guard can never silently degrade to popstate-only interception.
 */
export function useUnsavedChangesGuard(isDirty: boolean) {
  const blocker = useBlocker(isDirty);

  const confirmDiscard = useCallback(() => {
    if (blocker.state === "blocked") blocker.proceed();
  }, [blocker]);

  const cancelDiscard = useCallback(() => {
    if (blocker.state === "blocked") blocker.reset();
  }, [blocker]);

  useEffect(() => {
    if (!isDirty) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      // Legacy browsers only prompt when returnValue is set.
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  return {
    blocker,
    showConfirm: blocker.state === "blocked",
    confirmDiscard,
    cancelDiscard,
  };
}

type DirtyChangeType = "add" | "remove" | "position" | "replace";

/**
 * Node mutations that alter the saved graph (selection/drag-glue excluded).
 * Accepts any iterable of changes: plain arrays (unit tests) and xyflow v13
 * `NodeChangeset`s (iterable, unlike the v12 change arrays) both work.
 */
export function isDirtyingNodeChanges(changes: Iterable<{ type: string }>): boolean {
  const dirtying: DirtyChangeType[] = ["add", "remove", "position", "replace"];
  for (const change of changes) {
    if (dirtying.includes(change.type as DirtyChangeType)) return true;
  }
  return false;
}

/** Edge mutations that alter the saved graph (selection excluded). */
export function isDirtyingEdgeChanges(changes: Iterable<{ type: string }>): boolean {
  const dirtying: DirtyChangeType[] = ["add", "remove", "replace"];
  for (const change of changes) {
    if (dirtying.includes(change.type as DirtyChangeType)) return true;
  }
  return false;
}
