/**
 * Single-flight unauthorized signalling.
 *
 * The HTTP client cannot use React Router directly. It emits one event per
 * auth lapse; AuthProvider consumes it and navigates with `state.from` so the
 * login page can return the user to where they were.
 */

export const UNAUTHORIZED_EVENT = "ampy3:unauthorized";
export const RETURN_TO_KEY = "ampy3:returnTo";

/**
 * Browser-navigation seam for auth redirects. Kept as a mutable object so
 * tests can observe/stub the full-page redirect without triggering jsdom
 * navigation (which cannot be spied on directly).
 */
export const authNavigation = {
  plexLogin() {
    window.location.href = "/api/auth/plex/login";
  },
  loginPage() {
    window.location.href = "/login";
  },
};

export function safeReturnPath(value: unknown): string | null {
  if (typeof value !== "string" || !value.startsWith("/") || value.startsWith("//")) return null;
  return value;
}

export interface UnauthorizedDetail {
  from: string;
}

let unauthorizedDispatched = false;

export function emitUnauthorized(): void {
  // /login and /setup run without a session by design: a 401 there (e.g. the
  // settings probe from the setup wizard) must not bounce the user to /login.
  if (
    unauthorizedDispatched ||
    window.location.pathname === "/login" ||
    window.location.pathname === "/setup"
  )
    return;
  unauthorizedDispatched = true;
  const from = `${window.location.pathname}${window.location.search}${window.location.hash}`;
  window.dispatchEvent(
    new CustomEvent<UnauthorizedDetail>(UNAUTHORIZED_EVENT, { detail: { from } }),
  );
}

export function resetUnauthorized(): void {
  unauthorizedDispatched = false;
}

export function onUnauthorized(handler: (detail: UnauthorizedDetail) => void): () => void {
  const listener = (event: Event) => {
    handler((event as CustomEvent<UnauthorizedDetail>).detail);
  };
  window.addEventListener(UNAUTHORIZED_EVENT, listener);
  return () => window.removeEventListener(UNAUTHORIZED_EVENT, listener);
}
