import { Alert, Button, Card } from "@ui";
import { Navigate, useLocation, useSearchParams } from "react-router-dom";
import { Ampy3Icon } from "../components/ui/Ampy3Icon";
import { useAuth } from "../contexts/AuthContext";
import { useOidcConfig } from "../hooks/useOidcConfig";

const ERROR_MESSAGES: Record<string, string> = {
  not_authorized: "Your Plex account is not authorized to access this application.",
  auth_failed: "Authentication failed. Please try again.",
  token_exchange_failed: "Could not complete Plex authentication. Please try again.",
  profile_fetch_failed: "Could not retrieve your Plex profile. Please try again.",
  missing_pin: "Session expired. Please try logging in again.",
  invalid_pin: "Session expired. Please try logging in again.",
  oidc_failed: "Single sign-on failed. Please try again.",
  oidc_invalid_state: "Single sign-on session expired. Please try logging in again.",
  oidc_not_authorized: "Your single sign-on account is not authorized to access this application.",
};

function loginErrorMessage(errorKey: string | null): string | null {
  if (!errorKey) return null;
  // Object.hasOwn: hostile keys ("toString", "__proto__", ...) come from the
  // query string and must not resolve inherited Object.prototype members.
  return Object.hasOwn(ERROR_MESSAGES, errorKey) ? ERROR_MESSAGES[errorKey] : "An error occurred.";
}

export function LoginPage() {
  const { login, requireAuth, loading } = useAuth();
  const { enabled: oidcEnabled } = useOidcConfig();
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const from = (location.state as { from?: string } | null)?.from ?? "/";
  const errorMessage = loginErrorMessage(searchParams.get("error"));
  const oidcLoginHref = `/api/auth/oidc/login?next=${encodeURIComponent(from)}`;

  if (!loading && !requireAuth) {
    return <Navigate to="/" replace />;
  }

  return (
    <div className="min-h-screen flex items-center justify-center bg-bg-app">
      <div className="w-full max-w-sm mx-auto px-4">
        <Card variant="bordered" padding="lg" className="text-center">
          <div className="mb-6">
            <Ampy3Icon size={56} className="mx-auto" />
          </div>

          <h1 className="mb-8 text-section-title text-fg">Ampy3</h1>

          {errorMessage && (
            <Alert variant="error" className="mb-6">
              {errorMessage}
            </Alert>
          )}

          <Button type="button" variant="brand" onClick={() => login(from)} className="w-full">
            <svg
              viewBox="0 0 24 24"
              className="h-5 w-5"
              fill="currentColor"
              role="img"
              aria-label="Plex"
            >
              <path d="M12 0C5.373 0 0 5.373 0 12s5.373 12 12 12 12-5.373 12-12S18.627 0 12 0zm0 2.25c5.385 0 9.75 4.365 9.75 9.75S17.385 21.75 12 21.75 2.25 17.385 2.25 12 6.615 2.25 12 2.25zm-2.25 5v9.5l7.25-4.75L9.75 7.25z" />
            </svg>
            Sign in with Plex
          </Button>

          {oidcEnabled && (
            <Button asChild variant="secondary" className="mt-3 w-full">
              <a href={oidcLoginHref}>Sign in with single sign-on</a>
            </Button>
          )}
        </Card>
      </div>
    </div>
  );
}
