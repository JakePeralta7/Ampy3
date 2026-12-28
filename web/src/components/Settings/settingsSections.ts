import type { LucideIcon } from "lucide-react";
import {
  Globe,
  KeyRound,
  Lock,
  Plug,
  Radio,
  Server,
  Settings,
  SlidersHorizontal,
} from "lucide-react";

/** One route-backed Settings destination (one navigation level, ADR 0025 S1). */
export interface SettingsSection {
  path: string;
  label: string;
  icon: LucideIcon;
}

/**
 * The ten Settings destinations. This is the single list behind the desktop
 * sidebar sub-items, the mobile section selector and the Settings breadcrumbs,
 * so the three surfaces cannot drift from the router.
 */
export const SETTINGS_SECTIONS: readonly SettingsSection[] = [
  { path: "/settings/sources", label: "Sources", icon: Radio },
  { path: "/settings/targets", label: "Targets", icon: Server },
  { path: "/settings/matching", label: "Match Rules", icon: SlidersHorizontal },
  { path: "/settings/network", label: "Network", icon: Globe },
  { path: "/settings/infrastructure", label: "Infrastructure", icon: Settings },
  { path: "/settings/security", label: "Security", icon: Lock },
  { path: "/settings/tokens", label: "API Tokens", icon: KeyRound },
  { path: "/settings/server", label: "Server", icon: Server },
  { path: "/settings/connections", label: "Connections", icon: Plug },
  { path: "/settings/trusted-cas", label: "Trusted CAs", icon: Lock },
];

/** The section for a pathname, including detail routes such as matching/:ruleId. */
export function settingsSectionForPath(pathname: string): SettingsSection | null {
  return (
    SETTINGS_SECTIONS.find(
      (section) => pathname === section.path || pathname.startsWith(`${section.path}/`),
    ) ?? null
  );
}
