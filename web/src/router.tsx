import { QueryClientProvider } from "@tanstack/react-query";
import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import { createBrowserRouter, Navigate, type RouteObject } from "react-router-dom";
import { createQueryClient } from "./api/query-client";
import { CheckSetup } from "./components/auth/CheckSetup";
import { ProtectedRoute } from "./components/auth/ProtectedRoute";
import { ExploreLayout } from "./components/Explore/ExploreLayout";
import { Ampy3AppLayout } from "./components/layout/Ampy3AppLayout";
import { SettingsLayout } from "./components/Settings/SettingsLayout";
import { AuthProvider } from "./contexts/AuthContext";
import { AuditLogPage } from "./pages/AuditLog";
import { ExploreDeezerPage } from "./pages/ExploreDeezerPage";
import { ExploreYTMusicPage } from "./pages/ExploreYTMusicPage";
import { HomePage } from "./pages/Home";
import { InfrastructureSettingsPage } from "./pages/InfrastructureSettings";
import { LoginPage } from "./pages/Login";
import { MatchRulesPage } from "./pages/MatchRules";
import { NetworkSettingsPage } from "./pages/NetworkSettings";
import { RuleProgramPage } from "./pages/RuleProgram";
import { SecuritySettingsPage } from "./pages/SecuritySettings";
import { ServerSettingsPage } from "./pages/ServerSettings";
import { SourcesPage } from "./pages/Sources";
import { SyncsPage } from "./pages/Syncs";
import { TargetsPage } from "./pages/Targets";
import { UnifiedSetupPage } from "./pages/UnifiedSetup";

// RequireServer (a context stub that always reported `configured: true`
// with no consumers) was removed in Task 10; CheckSetup is the real gate.
// CheckSetup wraps OUTSIDE ProtectedRoute: on a fresh (unconfigured)
// install there is no session, so ProtectedRoute would bounce to /login
// before the setup verdict could ever redirect to /setup. The public
// setup-status probe decides first; ProtectedRoute owns auth afterwards.
const protectedServer = (element: React.ReactNode) => (
  <CheckSetup>
    <ProtectedRoute>{element}</ProtectedRoute>
  </CheckSetup>
);

export const routes: RouteObject[] = [
  {
    path: "/setup",
    element: <UnifiedSetupPage />,
  },
  {
    path: "/login",
    element: <LoginPage />,
  },
  {
    path: "/",
    element: protectedServer(<HomePage />),
  },
  {
    path: "/syncs",
    element: protectedServer(<SyncsPage />),
  },
  {
    path: "/explore",
    element: protectedServer(<ExploreLayout />),
    children: [
      { index: true, element: <Navigate to="ytmusic" replace /> },
      { path: "ytmusic", element: <ExploreYTMusicPage /> },
      { path: "deezer", element: <ExploreDeezerPage /> },
    ],
  },
  {
    path: "/audit",
    element: protectedServer(<AuditLogPage />),
  },
  {
    path: "/settings",
    element: (
      <CheckSetup>
        <ProtectedRoute>
          <SettingsLayout />
        </ProtectedRoute>
      </CheckSetup>
    ),
    children: [
      { index: true, element: <Navigate to="sources" replace /> },
      { path: "sources", element: <SourcesPage /> },
      { path: "targets", element: <TargetsPage /> },
      { path: "matching", element: <MatchRulesPage /> },
      { path: "matching/:ruleId", element: <RuleProgramPage /> },
      { path: "network", element: <NetworkSettingsPage /> },
      { path: "infrastructure", element: <InfrastructureSettingsPage /> },
      { path: "security", element: <SecuritySettingsPage /> },
      { path: "server", element: <ServerSettingsPage /> },
    ],
  },
];

/**
 * App router (data router).
 *
 * A data router is required for `useBlocker` (the rule editor's unsaved-changes
 * guard), which only works under `RouterProvider`/`createBrowserRouter` — the
 * old `<BrowserRouter>` + `useRoutes` setup has no navigation-blocking API, so
 * sidebar `Link` clicks and browser back could not be intercepted. The app
 * layout is the root layout route (rendering `<Outlet/>`); the UI adapter,
 * query, and auth providers sit inside it so their router hooks run inside
 * the provider. The QueryClientProvider wraps AuthProvider (the Plogger/
 * Dispatch shape) so a future Auth migration can use query hooks; Ampy3's
 * composition root is this root element rather than main.tsx because the
 * data router owns the providers.
 */
export function createAppBrowserRouter() {
  return createBrowserRouter([
    {
      path: "/",
      element: (
        <ReactRouterUiProvider>
          <QueryClientProvider client={createQueryClient()}>
            <AuthProvider>
              <Ampy3AppLayout />
            </AuthProvider>
          </QueryClientProvider>
        </ReactRouterUiProvider>
      ),
      children: routes,
    },
  ]);
}
