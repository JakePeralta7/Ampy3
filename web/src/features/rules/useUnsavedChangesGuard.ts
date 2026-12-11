import { useCallback, useEffect, useState } from "react";

/**
 * Guard against losing unsaved canvas edits.
 *
 * While dirty: the in-app Back action opens a confirm dialog instead of
 * navigating, browser-back re-pushes the current history entry and opens the
 * same dialog, and ``beforeunload`` asks the browser to warn on tab close.
 * Confirming discard clears the caller's dirty flag (via *onConfirmDiscard*)
 * and performs the navigation the caller supplies.
 */
export function useUnsavedChangesGuard(isDirty: boolean, onConfirmDiscard: () => void) {
  const [showConfirm, setShowConfirm] = useState(false);

  const requestBack = useCallback(() => {
    if (isDirty) {
      setShowConfirm(true);
    } else {
      onConfirmDiscard();
    }
  }, [isDirty, onConfirmDiscard]);

  const confirmDiscard = useCallback(() => {
    setShowConfirm(false);
    onConfirmDiscard();
  }, [onConfirmDiscard]);

  const cancelDiscard = useCallback(() => {
    setShowConfirm(false);
  }, []);

  useEffect(() => {
    if (!isDirty) return;
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [isDirty]);

  useEffect(() => {
    if (!isDirty) return;
    const handlePopState = () => {
      // Re-push so the router does not leave the editor; ask the user instead.
      window.history.pushState(null, "", window.location.href);
      setShowConfirm(true);
    };
    window.addEventListener("popstate", handlePopState);
    return () => window.removeEventListener("popstate", handlePopState);
  }, [isDirty]);

  return { showConfirm, requestBack, confirmDiscard, cancelDiscard };
}

type DirtyChangeType = "add" | "remove" | "position" | "replace";

/** Node mutations that alter the saved graph (selection/drag-glue excluded). */
export function isDirtyingNodeChanges(changes: readonly { type: string }[]): boolean {
  const dirtying: DirtyChangeType[] = ["add", "remove", "position", "replace"];
  return changes.some((change) => dirtying.includes(change.type as DirtyChangeType));
}

/** Edge mutations that alter the saved graph (selection excluded). */
export function isDirtyingEdgeChanges(changes: readonly { type: string }[]): boolean {
  const dirtying: DirtyChangeType[] = ["add", "remove", "replace"];
  return changes.some((change) => dirtying.includes(change.type as DirtyChangeType));
}
