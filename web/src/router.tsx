import { QueryClientProvider } from "@tanstack/react-query";
import { PageLayout } from "@ui";
import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import { SlidersHorizontal } from "lucide-react";
import { lazy, Suspense } from "react";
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
import { SecuritySettingsPage } from "./pages/SecuritySettings";
import { ServerSettingsPage } from "./pages/ServerSettings";
import { SourcesPage } from "./pages/Sources";
import { SyncsPage } from "./pages/Syncs";
import { TargetsPage } from "./pages/Targets";
import { UnifiedSetupPage } from "./pages/UnifiedSetup";

// The RuleProgram route is lazy-loaded: it statically pulls in
// ProgramCanvas and with it @xyflow/react (plus its CSS), which would
// otherwise sit in the entry chunk for every page. The dynamic import
// keeps xyflow (and the canvas subtree) in its own chunk, loaded only
// when the match-rule editor route is visited. Route path/params and
// the page's dirty-guard/save/clone behaviour are unchanged — only the
// seam moved. A stale-chunk load failure is normally recovered earlier
// by the vite:preloadError handler (see preloadError.ts); a non-stale
// failure rejects into the pathname-keyed RouteBoundary around the
// routed Outlet (Ampy3AppLayout), the same boundary every other page
// error uses, with the root ErrorBoundary in App.tsx as backstop.
const RuleProgramPage = lazy(() =>
  import("./pages/RuleProgram").then((module) => ({ default: module.RuleProgramPage })),
);

/**
 * Route-level loading fallback for the lazy RuleProgram chunk: the real
 * page shell (same PageLayout header the page itself renders) with a
 * bordered placeholder occupying the canvas/program area. Everything
 * outside the lazy route — app sidebar/header, SettingsLayout — renders
 * immediately; only the program area shows this placeholder until the
 * chunk lands, at (approximately) the canvas area's geometry.
 */
function RuleProgramLoadingFallback() {
  return (
    <PageLayout
      title="Match rule"
      icon={<SlidersHorizontal size={28} className="text-fg-muted" />}
      subtitle="Rule program canvas"
    >
      <div className="flex min-h-0 flex-1 flex-col" aria-hidden="true">
        <div className="flex-1 border border-border bg-bg-muted" />
        <div className="border-t border-border bg-bg-muted p-3 text-xs text-fg-subtle">
          <span className="invisible">Updated</span>
        </div>
      </div>
    </PageLayout>
  );
}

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
      {
        path: "matching/:ruleId",
        element: (
          <Suspense fallback={<RuleProgramLoadingFallback />}>
            <RuleProgramPage />
          </Suspense>
        ),
      },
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
