import { useQuery } from "@tanstack/react-query";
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
  LayoutDashboard,
  Monitor,
  Moon,
  Music2,
  RefreshCw,
  ScrollText,
  Sun,
  UserRound,
} from "lucide-react";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { exploreAPI } from "../../api/explore";
import { QUERY_KEYS } from "../../api/query-keys";
import { useAuth } from "../../contexts/AuthContext";
import { getExploreProviderIcon } from "../../features/explore/providerMeta";
import { useVersion } from "../../hooks/useVersion";
import { ICONS } from "../../lib/icons";
import { isSafeHttpUrl, safeImageUrl } from "../../lib/urls";
import { SETTINGS_SECTIONS } from "../Settings/settingsSections";
import { Ampy3Icon } from "../ui/Ampy3Icon";

function buildNavItems(exploreSub: NavItem["sub"]): NavItem[] {
  return [
    { path: "/", label: "Dashboard", icon: LayoutDashboard },
    { path: "/syncs", label: "Syncs", icon: Music2 },
    { path: "/missing-artists", label: "Missing Artists", icon: UserRound },
    {
      path: "/explore",
      label: "Explore",
      icon: Compass,
      sub: exploreSub,
    },
    { path: "/audit", label: "Audit Log", icon: ScrollText },
    {
      path: "/settings",
      label: "Settings",
      icon: Cog,
      sub: SETTINGS_SECTIONS.map(({ path, label, icon }) => ({ path, label, icon })),
    },
  ];
}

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

const HIDE_NAV_PATHS = ["/login", "/setup"];

export function Ampy3AppLayout() {
  const { user, logout, requireAuth } = useAuth();
  const { version, repositoryUrl } = useVersion();
  const { pathname } = useLocation();
  const providersQuery = useQuery({
    queryKey: QUERY_KEYS.exploreProviders,
    queryFn: ({ signal }) => exploreAPI.listProviders(signal),
    enabled: requireAuth && !HIDE_NAV_PATHS.includes(pathname),
  });
  const exploreSub = (providersQuery.data ?? []).map((provider) => ({
    path: `/explore/${provider.provider_id}`,
    label: provider.display_name,
    icon: getExploreProviderIcon(provider.provider_id),
  }));
  const navItems = buildNavItems(exploreSub.length > 0 ? exploreSub : undefined);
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
      items={navItems}
      brand={<Ampy3Icon size={32} className="shrink-0" />}
      title="Ampy3"
      subtitle={version ? `v${version}` : undefined}
      user={requireAuth ? (user?.username ?? null) : null}
      userAvatar={requireAuth ? userAvatar : undefined}
      onLogout={requireAuth ? logout : undefined}
      storageKey="ampy3:sidebar-collapsed"
      footerLinks={footerLinks}
      hideNavOn={HIDE_NAV_PATHS}
      header={
        <div className="flex justify-end border-b border-border bg-bg-surface px-6 py-2 lg:px-8">
          <ThemeToggle />
        </div>
      }
      toaster={<ThemedToaster position="bottom-right" richColors closeButton duration={4000} />}
    >
      <RouteBoundary />
    </AppLayout>
  );
}
