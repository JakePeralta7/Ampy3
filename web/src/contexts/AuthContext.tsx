import { createContext, type ReactNode, useContext, useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { apiGet, apiPost } from "../api/client";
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

export function AuthProvider({ children }: { children: ReactNode }) {
  const navigate = useNavigate();
  const [user, setUser] = useState<AuthUser | null>(null);
  const [requireAuth, setRequireAuth] = useState(true);
  const [loading, setLoading] = useState(true);

  useEffect(
    () =>
      onUnauthorized(({ from }) => {
        setUser(null);
        navigate("/login", { replace: true, state: { from } });
      }),
    [navigate],
  );

  useEffect(() => {
    if (user) resetUnauthorized();
  }, [user]);

  useEffect(() => {
    // Session probe: a 401 here is the ordinary "not logged in" outcome on
    // every fresh load. Suppress the global unauthorized redirect so
    // ProtectedRoute (with its `from` state) owns the bounce to /login —
    // including on /setup, which must never be yanked to /login.
    apiGet<{ require_auth?: boolean }>("/auth/me", { suppressUnauthorized: true })
      .then((data) => {
        setUser(data as AuthUser);
        setRequireAuth(data.require_auth ?? true);
      })
      .catch(() => setUser(null))
      .finally(() => setLoading(false));
  }, []);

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
    setUser(null);
    window.location.href = "/login";
  };

  return (
    <AuthContext.Provider value={{ user, requireAuth, loading, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}
