import { QueryClientProvider } from "@tanstack/react-query";
import { FirstRunShell, PageLayout, Skeleton } from "@ui";
import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import { Lock, SlidersHorizontal, UserRound } from "lucide-react";
import { lazy, Suspense } from "react";
import { createBrowserRouter, Navigate, type RouteObject } from "react-router-dom";
import { createQueryClient } from "./api/query-client";
import { CheckSetup } from "./components/auth/CheckSetup";
import { ProtectedRoute } from "./components/auth/ProtectedRoute";
import { ExploreLayout } from "./components/Explore/ExploreLayout";
import { Ampy3AppLayout } from "./components/layout/Ampy3AppLayout";
import { SettingsLayout } from "./components/Settings/SettingsLayout";
import { SettingsPageLayout } from "./components/Settings/SettingsPageLayout";
import { Ampy3Icon } from "./components/ui/Ampy3Icon";
import { AuthProvider } from "./contexts/AuthContext";
import { ApiTokensSettingsPage } from "./pages/ApiTokensSettings";
import { AuditLogPage } from "./pages/AuditLog";
import { ConnectionsSettingsPage } from "./pages/ConnectionsSettings";
import { ExploreDeezerPage } from "./pages/ExploreDeezerPage";
import { ExploreYTMusicPage } from "./pages/ExploreYTMusicPage";
import { HomePage } from "./pages/Home";
import { InfrastructureSettingsPage } from "./pages/InfrastructureSettings";
import { LoginPage } from "./pages/Login";
import { NetworkSettingsPage } from "./pages/NetworkSettings";
import { SecuritySettingsPage } from "./pages/SecuritySettings";
import { ServerSettingsPage } from "./pages/ServerSettings";
import { SourcesPage } from "./pages/Sources";
import { SyncsPage } from "./pages/Syncs";
import { TargetsPage } from "./pages/Targets";

// The RuleProgram route is lazy-loaded: it statically pulls in
// ProgramCanvas and with it @xyflow/react (plus its CSS), which would
// otherwise sit in the entry chunk for every page. The dynamic import
// keeps xyflow (and the canvas subtree) in its own chunk, loaded only
// when the match-rule editor route is visited. Route path/params and
// the page's dirty-guard/save/clone behaviour are unchanged — only the
// seam moved. A stale-chunk load failure is normally recovered earlier
// by the vite:preloadError handler (see @ui/lib/preloadError); a non-stale
// failure rejects into the pathname-keyed RouteBoundary around the
// routed Outlet (Ampy3AppLayout), the same boundary every other page
// error uses, with the root ErrorBoundary in App.tsx as backstop.
const RuleProgramPage = lazy(() =>
  import("./pages/RuleProgram").then((module) => ({ default: module.RuleProgramPage })),
);

// The Match Rules list page is lazy-loaded for the same entry-chunk budget:
// it is the only consumer of RuleList/TestPanel (and its test-rules UI), and
// the Trusted CAs route pushed the eager entry chunk just over 795 KB. The
// settings shell (sidebar/selector) renders immediately; only the route body
// waits on the chunk.
const MatchRulesPage = lazy(() =>
  import("./pages/MatchRules").then((module) => ({ default: module.MatchRulesPage })),
);

// The setup wizard route is lazy-loaded for the same reason: since the
// RHF+zod pilot it is the only consumer of react-hook-form, zod, and
// @hookform/resolvers, and statically importing it put all three in the
// entry chunk (819.56 kB measured, over the 795 kB bundle budget, vs
// 693.91 kB at the post-bump baseline). The dynamic import keeps them in
// a setup-only chunk. Route path and ?step= semantics are unchanged -
// only the seam moved; stale-chunk recovery is the same vite:preloadError
// handler plus the routed Outlet boundary as for RuleProgram above.
const UnifiedSetupPage = lazy(() =>
  import("./pages/UnifiedSetup").then((module) => ({ default: module.UnifiedSetupPage })),
);

// Trusted CA settings are lazy-loaded to keep the certificate form/upload
// flow out of the entry chunk (which sits at the 795 KB budget). The page
// keeps the standard SettingsPageLayout shell while its chunk loads.
const TrustedCasSettingsPage = lazy(() =>
  import("./pages/TrustedCasSettings").then((module) => ({
    default: module.TrustedCasSettingsPage,
  })),
);

// Missing Artists is lazy-loaded to keep the preview workspace and its stats
// out of the entry chunk (which sits at the 795 KB budget). The page opens
// with the shared PageLayout shell while its chunk loads.
const MissingArtistsPage = lazy(() =>
  import("./pages/MissingArtists").then((module) => ({
    default: module.MissingArtistsPage,
  })),
);

/**
 * Route-level loading fallback for the lazy setup chunk: the real
 * first-run shell (same brand row, title, and footer the wizard renders)
 * with a bordered placeholder where the wizard body lands.
 */
function UnifiedSetupLoadingFallback() {
  return (
    <FirstRunShell
      appName="Ampy3"
      title="Welcome to Ampy3"
      icon={<Ampy3Icon size={32} className="shrink-0" />}
      footerMeta={<span>First access is protected by a single-use setup token.</span>}
    >
      <div className="min-h-40 border border-border bg-bg-muted" aria-hidden="true" />
    </FirstRunShell>
  );
}

function MatchRulesLoadingFallback() {
  return (
    <SettingsPageLayout
      title="Match Rules"
      breadcrumbLabel="Match Rules"
      icon={<SlidersHorizontal size={28} className="text-fg-muted" />}
      subtitle="Configure matching rules"
    >
      <div className="min-h-40 border border-border bg-bg-muted" aria-hidden="true" />
    </SettingsPageLayout>
  );
}

function TrustedCasSettingsLoadingFallback() {
  return (
    <SettingsPageLayout
      title="Trusted CAs"
      breadcrumbLabel="Trusted CAs"
      icon={<Lock size={28} className="text-fg-muted" />}
      subtitle="Custom certificate authorities used for outbound TLS verification"
    >
      <div className="min-h-40 border border-border bg-bg-muted" aria-hidden="true" />
    </SettingsPageLayout>
  );
}

function MissingArtistsLoadingFallback() {
  return (
    <PageLayout
      title="Missing Artists"
      subtitle="Preview unmatched artists from your synced playlists and add them to Lidarr"
      icon={<UserRound size={28} className="text-fg-muted" aria-hidden="true" />}
    >
      <div className="space-y-4" aria-hidden="true">
        <Skeleton className="h-28" />
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 xl:grid-cols-4">
          <Skeleton className="h-24" />
          <Skeleton className="h-24" />
          <Skeleton className="h-24" />
          <Skeleton className="h-24" />
        </div>
      </div>
    </PageLayout>
  );
}

/**
 * Route-level loading fallback for the lazy RuleProgram chunk: the real
 * page shell (same SettingsPageLayout header the page itself renders) with a
 * bordered placeholder occupying the canvas/program area. Everything
 * outside the lazy route — app sidebar/header, SettingsLayout — renders
 * immediately; only the program area shows this placeholder until the
 * chunk lands, at (approximately) the canvas area's geometry.
 */
function RuleProgramLoadingFallback() {
  return (
    <SettingsPageLayout
      title="Match rule"
      breadcrumbLabel="Match rules / Rule editor"
      icon={<SlidersHorizontal size={28} className="text-fg-muted" />}
      subtitle="Rule program canvas"
    >
      <div className="flex min-h-0 flex-1 flex-col" aria-hidden="true">
        <div className="flex-1 border border-border bg-bg-muted" />
        <div className="border-t border-border bg-bg-muted p-3 text-xs text-fg-subtle">
          <span className="invisible">Updated</span>
        </div>
      </div>
    </SettingsPageLayout>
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
    element: (
      <Suspense fallback={<UnifiedSetupLoadingFallback />}>
        <UnifiedSetupPage />
      </Suspense>
    ),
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
    path: "/missing-artists",
    element: protectedServer(
      <Suspense fallback={<MissingArtistsLoadingFallback />}>
        <MissingArtistsPage />
      </Suspense>,
    ),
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
      {
        path: "matching",
        element: (
          <Suspense fallback={<MatchRulesLoadingFallback />}>
            <MatchRulesPage />
          </Suspense>
        ),
      },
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
      { path: "tokens", element: <ApiTokensSettingsPage /> },
      { path: "server", element: <ServerSettingsPage /> },
      { path: "connections", element: <ConnectionsSettingsPage /> },
      {
        path: "trusted-cas",
        element: (
          <Suspense fallback={<TrustedCasSettingsLoadingFallback />}>
            <TrustedCasSettingsPage />
          </Suspense>
        ),
      },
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
