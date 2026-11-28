import { AppLayout, type NavFooterLink, type NavItem } from "@ui";
import {
  Cog,
  Compass,
  Globe,
  LayoutDashboard,
  Lock,
  Music2,
  Radio,
  ScrollText,
  Server,
  Settings,
  SlidersHorizontal,
} from "lucide-react";
import { useEffect, useState } from "react";
import { Toaster } from "sonner";
import githubSvg from "../../assets/github.svg";
import { useAuth } from "../../contexts/AuthContext";
import { useVersion } from "../../hooks/useVersion";
import { AppRoutes } from "../../router";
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
      { path: "/settings/server", label: "Server", icon: Server },
    ],
  },
];

function AppToaster() {
  const [theme, setTheme] = useState<"light" | "dark">(
    document.documentElement.classList.contains("dark") ? "dark" : "light",
  );

  useEffect(() => {
    const observer = new MutationObserver(() => {
      setTheme(document.documentElement.classList.contains("dark") ? "dark" : "light");
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    return () => observer.disconnect();
  }, []);

  return (
    <Toaster
      theme={theme}
      position="bottom-right"
      richColors
      closeButton
      toastOptions={{ duration: 4000 }}
    />
  );
}

export function Ampy3AppLayout() {
  const { user, logout, requireAuth } = useAuth();
  const { version, repositoryUrl } = useVersion();

  const footerLinks: NavFooterLink[] = repositoryUrl
    ? [
        {
          href: repositoryUrl,
          label: "GitHub",
          title: "View on GitHub",
          icon: <img src={githubSvg} alt="GitHub" width={16} height={16} className="shrink-0" />,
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
      userAvatar={requireAuth ? (user?.thumb ?? undefined) : undefined}
      onLogout={requireAuth ? logout : undefined}
      storageKey="ampy3:sidebar-collapsed"
      footerLinks={footerLinks}
      hideNavOn={["/login", "/setup"]}
      toaster={<AppToaster />}
    >
      <AppRoutes />
    </AppLayout>
  );
}
