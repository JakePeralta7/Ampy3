import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useEffect } from "react";
import { useNavigate } from "react-router-dom";
import { apiGet, apiPost } from "../api/client";
import { QUERY_KEYS } from "../api/query-keys";
import {
  onUnauthorized,
  RETURN_TO_KEY,
  resetUnauthorized,
  safeReturnPath,
} from "../lib/authEvents";

export interface AuthUser {
  plex_user_id: string;
  username: string;
  email: string | null;
  thumb: string | null;
}

type MeResponse = AuthUser & { require_auth?: boolean };

interface AuthContextValue {
  user: AuthUser | null;
  requireAuth: boolean;
  loading: boolean;
  login: (from?: string) => void;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue>({
  user: null,
  requireAuth: true,
  loading: true,
  login: () => {},
  logout: async () => {},
});

export function useAuth() {
  return useContext(AuthContext);
}

/**
 * Session probe on TanStack Query (last, with the setup probes). The
 * /auth/me read suppresses the global unauthorized redirect so
 * ProtectedRoute (with its `from` state) owns the bounce to /login.
 * retry: false preserves the old one-shot probe: a 401 is the ordinary
 * not-logged-in outcome, and any other failure fails closed exactly
 * once. The user derives from the cached /me payload regardless of a
 * later refetch error - a failed re-probe must never nullify an
 * authenticated cache (T40 lesson); only the 401 handler and logout
 * clear it.
 */
export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const { data, isLoading } = useQuery({
    queryKey: QUERY_KEYS.authMe,
    queryFn: ({ signal }) => apiGet<MeResponse>("/auth/me", { suppressUnauthorized: true, signal }),
    staleTime: Infinity,
    retry: false,
  });

  const user = data ?? null;
  const requireAuth = data?.require_auth ?? true;
  const loading = isLoading;

  useEffect(
    () =>
      onUnauthorized(({ from }) => {
        queryClient.setQueryData<MeResponse | null>(QUERY_KEYS.authMe, null);
        navigate("/login", { replace: true, state: { from } });
      }),
    [navigate, queryClient],
  );

  useEffect(() => {
    if (user) resetUnauthorized();
  }, [user]);

  useEffect(() => {
    if (loading || !user) return;
    const stored = sessionStorage.getItem(RETURN_TO_KEY);
    if (!stored) return;
    sessionStorage.removeItem(RETURN_TO_KEY);
    const returnTo = safeReturnPath(stored);
    if (returnTo) navigate(returnTo, { replace: true });
  }, [loading, user, navigate]);

  const login = (from?: string) => {
    const returnTo = safeReturnPath(from);
    if (returnTo && returnTo !== "/login") {
      sessionStorage.setItem(RETURN_TO_KEY, returnTo);
    } else {
      sessionStorage.removeItem(RETURN_TO_KEY);
    }
    window.location.href = "/api/auth/plex/login";
  };

  const logout = async () => {
    try {
      await apiPost("/auth/logout");
    } catch {
      // cookie may already be cleared
    }
    queryClient.setQueryData<MeResponse | null>(QUERY_KEYS.authMe, null);
    window.location.href = "/login";
  };

  return (
    <AuthContext.Provider value={{ user, requireAuth, loading, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}
