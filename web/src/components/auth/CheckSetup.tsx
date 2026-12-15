import { Alert, Button, LoadingSpinner } from "@ui";
import { useCallback, useState } from "react";
import { Navigate } from "react-router-dom";
import { isUnauthorizedError } from "../../api/client";
import { useSetupStatusProbe } from "../../hooks/useSetupProbes";
import { getErrorMessage } from "../../lib/utils";

/**
 * Gate for configured instances: probe the public setup-status endpoint
 * (TanStack query, see useSetupProbes) and redirect to /setup only on a
 * definitive `secret_key_set === false`.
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
 *
 * Snapshot semantics preserved: a previously successful probe is served
 * synchronously from the query cache (staleTime Infinity), so navigations
 * show no spinner; failures are never cached as data, so Retry refetches.
 */
export function CheckSetup({ children }: { children: React.ReactNode }) {
  const { data, error, isLoading, refetch } = useSetupStatusProbe();
  const [retrying, setRetrying] = useState(false);

  const retry = useCallback(async () => {
    setRetrying(true);
    try {
      await refetch();
    } finally {
      setRetrying(false);
    }
  }, [refetch]);

  if (data === undefined && (isLoading || retrying)) {
    return <LoadingSpinner />;
  }

  if (data === undefined && error) {
    if (isUnauthorizedError(error)) {
      // ProtectedRoute owns the unauthenticated case.
      return <>{children}</>;
    }
    return (
      <div className="flex min-h-75 items-center justify-center p-8">
        <div className="w-full max-w-md space-y-4">
          <Alert variant="error">{getErrorMessage(error, "Failed to verify setup state")}</Alert>
          <Button type="button" onClick={() => void retry()} className="w-full">
            Retry
          </Button>
        </div>
      </div>
    );
  }

  if (data === undefined) {
    return <LoadingSpinner />;
  }

  if (data.secret_key_set === true) {
    return <>{children}</>;
  }

  return <Navigate to="/setup" replace />;
}
