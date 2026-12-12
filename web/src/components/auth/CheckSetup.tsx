import { Alert, Button, LoadingSpinner } from "@ui";
import { useCallback, useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { isUnauthorizedError } from "../../api/client";
import { settingsAPI } from "../../api/settings";
import { getErrorMessage } from "../../lib/utils";

type SetupState = "loading" | "complete" | "incomplete" | "error";

/**
 * Gate for configured instances: probe the public setup-status endpoint
 * (cached across navigations via settingsAPI.getCachedSetupStatus) and
 * redirect to /setup only on a definitive `secret_key_set === false`.
 *
 * This probe is the single setup verdict source. The full settings GET
 * cannot drive it: while unconfigured (or without a session) that route is
 * denied, so a settings-based verdict could never reach "incomplete" on a
 * fresh install. The setup-status probe answers in every state and carries
 * no secret material. CheckSetup mounts OUTSIDE ProtectedRoute so this
 * verdict runs before the auth verdict; ProtectedRoute then owns login.
 *
 * Failure semantics (consistent, deliberately not conflated):
 * - 401 = no session: not a setup verdict at all. Defer to ProtectedRoute,
 *   which owns the login redirect.
 * - Network error / 5xx / other failures = retryable error state rendered
 *   inline. They are neither "setup complete" nor a redirect to /setup.
 * - Only an authoritative setup-status payload decides complete vs incomplete.
 */
export function CheckSetup({ children }: { children: React.ReactNode }) {
  const [state, setState] = useState<SetupState>(() => {
    // Synchronous snapshot avoids a spinner flash on every navigation once
    // the probe has resolved.
    const snapshot = settingsAPI.getCachedSetupStatusSnapshot();
    if (!snapshot) return "loading";
    return snapshot.secret_key_set === true ? "complete" : "incomplete";
  });
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const probeOnce = useCallback(
    async (force: boolean, isCancelled: () => boolean = () => false) => {
      if (force) {
        settingsAPI.invalidateCachedSetupStatus();
        setState("loading");
      }
      try {
        const data = await settingsAPI.getCachedSetupStatus();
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
    let cancelled = false;
    void probeOnce(false, () => cancelled);
    return () => {
      cancelled = true;
    };
  }, [probeOnce]);

  if (state === "loading") {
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
