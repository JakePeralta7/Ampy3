import { ConfirmDialog } from "@ui";
import {
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useUnsavedChangesGuard } from "../../features/rules/useUnsavedChangesGuard";

interface DraftRegistration {
  dirty: boolean;
  label: string;
  discard: () => void;
}

interface SettingsDraftGuardContextValue {
  register: (id: string, registration: DraftRegistration | null) => void;
}

const SettingsDraftGuardContext = createContext<SettingsDraftGuardContextValue | null>(null);

/**
 * One leave guard for the whole Settings area: each mounted page/card registers
 * its draft (dirty flag, label and discard callback), `useBlocker` holds any
 * in-app navigation while something is dirty, and the dialog's confirm action
 * discards every registered draft before proceeding. It also owns the
 * `beforeunload` warning for reload/tab close. Must render under the data router.
 */
export function SettingsDraftGuardProvider({ children }: { children: ReactNode }) {
  const [registrations, setRegistrations] = useState<ReadonlyMap<string, DraftRegistration>>(
    () => new Map(),
  );

  const register = useCallback((id: string, registration: DraftRegistration | null) => {
    setRegistrations((previous) => {
      const current = previous.get(id);
      if (registration === null) {
        if (!current) return previous;
        const next = new Map(previous);
        next.delete(id);
        return next;
      }
      if (current?.dirty === registration.dirty && current.label === registration.label) {
        return previous;
      }
      const next = new Map(previous);
      next.set(id, registration);
      return next;
    });
  }, []);

  const dirtyEntries = useMemo(
    () => [...registrations.values()].filter((registration) => registration.dirty),
    [registrations],
  );
  const guard = useUnsavedChangesGuard(dirtyEntries.length > 0);

  const handleConfirm = () => {
    for (const entry of dirtyEntries) entry.discard();
    guard.confirmDiscard();
  };

  const scopes = [...new Set(dirtyEntries.map((entry) => entry.label))].join(", ");
  const contextValue = useMemo(() => ({ register }), [register]);

  return (
    <SettingsDraftGuardContext.Provider value={contextValue}>
      {children}
      <ConfirmDialog
        open={guard.showConfirm}
        onCancel={guard.cancelDiscard}
        onConfirm={handleConfirm}
        title="Leave Settings?"
        message={`You have unsaved changes${scopes ? ` (${scopes})` : ""}. Leaving now discards them.`}
        confirmLabel="Discard all changes"
        cancelLabel="Stay"
        variant="danger"
      />
    </SettingsDraftGuardContext.Provider>
  );
}

/**
 * Register a draft with the surrounding Settings leave guard. A no-op outside
 * the provider (bare page tests), so pages can call it unconditionally.
 */
export function useRegisterSettingsDraft(
  id: string,
  label: string,
  dirty: boolean,
  discard: () => void,
): void {
  const context = useContext(SettingsDraftGuardContext);
  const discardRef = useRef(discard);
  discardRef.current = discard;
  const stableDiscard = useCallback(() => discardRef.current(), []);

  useEffect(() => {
    if (!context) return;
    context.register(id, { dirty, label, discard: stableDiscard });
  }, [context, id, label, dirty, stableDiscard]);

  useEffect(() => {
    if (!context) return;
    return () => context.register(id, null);
  }, [context, id]);
}
