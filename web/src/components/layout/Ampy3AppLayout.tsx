import {
  AppLayout,
  Button,
  ErrorBoundary,
  type NavFooterLink,
  type NavItem,
  useIsDark,
  useTheme,
} from "@ui";
import { ThemedToaster } from "@ui/adapters/themed-sonner";
import {
  Cog,
  Compass,
  Globe,
  KeyRound,
  LayoutDashboard,
  Lock,
  Monitor,
  Moon,
  Music2,
  Plug,
  Radio,
  RefreshCw,
  ScrollText,
  Server,
  Settings,
  SlidersHorizontal,
  Sun,
} from "lucide-react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../../contexts/AuthContext";
import {
  SourceCatalogProvider,
  shouldLoadSourceCatalog,
} from "../../contexts/SourceCatalogContext";
import { useVersion } from "../../hooks/useVersion";
import { ICONS } from "../../lib/icons";
import { isSafeHttpUrl, safeImageUrl } from "../../lib/urls";
import { Ampy3Icon } from "../ui/Ampy3Icon";
import { DeezerIcon, YouTubeMusicIcon } from "../ui/SourceIcon";

const NAV_ITEMS: NavItem[] = [
  { path: "/", label: "Dashboard", icon: LayoutDashboard },
  { path: "/syncs", label: "Syncs", icon: Music2 },
  {
    path: "/explore",
    label: "Explore",
    icon: Compass,
    sub: [
      { path: "/explore/ytmusic", label: "YouTube Music", icon: YouTubeMusicIcon },
      { path: "/explore/deezer", label: "Deezer", icon: DeezerIcon },
    ],
  },
  { path: "/audit", label: "Audit Log", icon: ScrollText },
  {
    path: "/settings",
    label: "Settings",
    icon: Cog,
    sub: [
      { path: "/settings/sources", label: "Sources", icon: Radio },
      { path: "/settings/targets", label: "Targets", icon: Server },
      { path: "/settings/matching", label: "Match Rules", icon: SlidersHorizontal },
      { path: "/settings/network", label: "Network", icon: Globe },
      { path: "/settings/infrastructure", label: "Infrastructure", icon: Settings },
      { path: "/settings/security", label: "Security", icon: Lock },
      { path: "/settings/tokens", label: "API Tokens", icon: KeyRound },
      { path: "/settings/server", label: "Server", icon: Server },
      { path: "/settings/connections", label: "Connections", icon: Plug },
    ],
  },
];

function ThemeToggle() {
  const { theme, setTheme } = useTheme();
  const next = theme === "system" ? "light" : theme === "light" ? "dark" : "system";
  const Icon = theme === "system" ? Monitor : theme === "light" ? Sun : Moon;
  const label =
    theme === "system" ? "System theme" : theme === "light" ? "Light theme" : "Dark theme";

  return (
    <Button
      variant="ghost"
      size="sm"
      onClick={() => setTheme(next)}
      aria-label={`${label}. Switch to ${next} theme.`}
      title={`${label} (click for ${next})`}
      icon={<Icon size={16} />}
    />
  );
}

function GitHubIcon() {
  const dark = useIsDark();
  return (
    <img
      src={dark ? ICONS.githubLight : ICONS.github}
      alt="GitHub"
      width={16}
      height={16}
      className="shrink-0"
    />
  );
}

function RouteErrorFallback() {
  const navigate = useNavigate();
  return (
    <div className="flex min-h-75 items-center justify-center p-8">
      <div className="text-center max-w-md">
        <h2 className="text-lg font-semibold text-fg mb-2">Couldn't load this page</h2>
        <p className="text-sm text-fg-muted mb-4">
          This page hit an unexpected error. Reload it, or head back to the dashboard.
        </p>
        <div className="flex items-center justify-center gap-2">
          <Button
            variant="primary"
            icon={<RefreshCw size={14} />}
            onClick={() => window.location.reload()}
          >
            Reload page
          </Button>
          <Button variant="secondary" onClick={() => navigate("/")}>
            Go to dashboard
          </Button>
        </div>
      </div>
    </div>
  );
}

/**
 * Pathname-keyed boundary around the routed pages (the G/A pattern):
 * a render error in a page shows the reload/home fallback instead of a
 * blank screen, and navigating to a new pathname remounts the boundary
 * so the fallback never sticks.
 */
export function RouteBoundary() {
  const { pathname } = useLocation();
  return (
    <ErrorBoundary key={pathname} fallback={<RouteErrorFallback />}>
      <Outlet />
    </ErrorBoundary>
  );
}

export function Ampy3AppLayout() {
  const { user, logout, requireAuth, loading } = useAuth();
  const { pathname } = useLocation();
  // Public routes have no session and protected deep links are unauthenticated
  // until the /auth/me probe resolves; firing the catalog query before then
  // would only 401 and retry.
  const catalogEnabled = shouldLoadSourceCatalog({ pathname, user, loading });
  const { version, repositoryUrl } = useVersion();
  const safeRepositoryUrl = isSafeHttpUrl(repositoryUrl) ? repositoryUrl : null;
  const userAvatar = safeImageUrl(user?.thumb ?? undefined);

  const footerLinks: NavFooterLink[] = safeRepositoryUrl
    ? [
        {
          href: safeRepositoryUrl,
          label: "GitHub",
          title: "View on GitHub",
          icon: <GitHubIcon />,
        },
      ]
    : [];

  return (
    <AppLayout
      items={NAV_ITEMS}
      brand={<Ampy3Icon size={32} className="shrink-0" />}
      title="Ampy3"
      subtitle={version ? `v${version}` : undefined}
      user={requireAuth ? (user?.username ?? null) : null}
      userAvatar={requireAuth ? userAvatar : undefined}
      onLogout={requireAuth ? logout : undefined}
      storageKey="ampy3:sidebar-collapsed"
      footerLinks={footerLinks}
      hideNavOn={["/login", "/setup"]}
      header={
        <div className="flex justify-end border-b border-border bg-bg-surface px-6 py-2 lg:px-8">
          <ThemeToggle />
        </div>
      }
      toaster={<ThemedToaster position="bottom-right" richColors closeButton duration={4000} />}
    >
      <SourceCatalogProvider enabled={catalogEnabled}>
        <RouteBoundary />
      </SourceCatalogProvider>
    </AppLayout>
  );
}
