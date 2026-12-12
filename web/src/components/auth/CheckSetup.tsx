import { Alert, Button, LoadingSpinner } from "@ui";
import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { isUnauthorizedError } from "../../api/client";
import { settingsAPI } from "../../api/settings";
import { useAuth } from "../../contexts/AuthContext";
import { getErrorMessage } from "../../lib/utils";

type SetupState = "loading" | "complete" | "incomplete" | "error";

/**
 * Gate for configured instances: probe settings (cached across navigations
 * via settingsAPI.getCachedSettings) and redirect to /setup only on a
 * definitive `secret_key_set === false`.
 *
 * Failure semantics (consistent, deliberately not conflated):
 * - 401 = no session: not a setup verdict at all. Defer to ProtectedRoute,
 *   which owns the login redirect.
 * - Network error / 5xx / other failures = retryable error state rendered
 *   inline. They are neither "setup complete" nor a redirect to /setup.
 * - Only an authoritative settings payload decides complete vs incomplete.
 */
export function CheckSetup({ children }: { children: React.ReactNode }) {
  const { user, requireAuth, loading } = useAuth();
  const [state, setState] = useState<SetupState>(() => {
    // Synchronous snapshot avoids a spinner flash on every navigation once
    // the probe has resolved.
    const snapshot = settingsAPI.getCachedSettingsSnapshot();
    if (!snapshot) return "loading";
    return snapshot.secret_key_set === true ? "complete" : "incomplete";
  });
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const probeOnce = useCallback(
    async (force: boolean, isCancelled: () => boolean = () => false) => {
      if (force) {
        settingsAPI.invalidateCachedSettings();
        setState("loading");
      }
      try {
        const data = await settingsAPI.getCachedSettings();
        if (isCancelled()) return;
        setErrorMessage(null);
        setState(data.secret_key_set === true ? "complete" : "incomplete");
      } catch (err) {
        if (isCancelled()) return;
        if (isUnauthorizedError(err)) {
          // ProtectedRoute owns the unauthenticated case.
          setErrorMessage(null);
          setState("complete");
          return;
        }
        setErrorMessage(getErrorMessage(err, "Failed to verify setup state"));
        setState("error");
      }
    },
    [],
  );

  useEffect(() => {
    if (loading) return;
    if (requireAuth && !user) {
      // ProtectedRoute owns the unauthenticated case; settings cannot be
      // read without a session, so don't misreport that as incomplete setup.
      setState("complete");
      return;
    }
    let cancelled = false;
    void probeOnce(false, () => cancelled);
    return () => {
      cancelled = true;
    };
  }, [loading, requireAuth, user, probeOnce]);

  if (loading || state === "loading") {
    return <LoadingSpinner />;
  }

  if (state === "incomplete") {
    return <Navigate to="/setup" replace />;
  }

  if (state === "error") {
    return (
      <div className="flex min-h-75 items-center justify-center p-8">
        <div className="w-full max-w-md space-y-4">
          <Alert variant="error">{errorMessage ?? "Failed to verify setup state"}</Alert>
          <Button type="button" onClick={() => void probeOnce(true)} className="w-full">
            Retry
          </Button>
        </div>
      </div>
    );
  }

  return <>{children}</>;
}
