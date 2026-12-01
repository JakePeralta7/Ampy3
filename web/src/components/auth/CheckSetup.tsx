import { LoadingSpinner } from "@ui";
import { useEffect, useState } from "react";
import { Navigate } from "react-router-dom";
import { useAuth } from "../../contexts/AuthContext";

export function CheckSetup({ children }: { children: React.ReactNode }) {
  const { user, requireAuth, loading } = useAuth();
  const [setupComplete, setSetupComplete] = useState<boolean | null>(null);

  useEffect(() => {
    if (loading) return;
    if (requireAuth && !user) {
      // ProtectedRoute owns the unauthenticated case; settings cannot be
      // read without a session, so don't misreport that as incomplete setup.
      setSetupComplete(true);
      return;
    }
    let cancelled = false;

    const checkSetup = async () => {
      try {
        const response = await fetch("/api/v1/settings/");
        if (cancelled) return;
        if (response.status === 401) {
          // Auth is handled by ProtectedRoute. A 401 means "log in", not
          // "setup incomplete" — settings requires an authenticated caller.
          setSetupComplete(true);
          return;
        }
        if (response.ok) {
          const data = await response.json();
          setSetupComplete(data.secret_key_set === true);
        } else {
          setSetupComplete(false);
        }
      } catch {
        // Network failures must not send an authenticated user to /setup.
        if (!cancelled) setSetupComplete(true);
      }
    };

    checkSetup();
    return () => {
      cancelled = true;
    };
  }, [loading, requireAuth, user]);

  if (loading || setupComplete === null) {
    return <LoadingSpinner />;
  }

  if (!setupComplete) {
    return <Navigate to="/setup" replace />;
  }

  return <>{children}</>;
}
