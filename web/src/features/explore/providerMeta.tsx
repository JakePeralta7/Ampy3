import { Compass } from "lucide-react";
import type { ComponentType } from "react";
import { DeezerIcon, YouTubeMusicIcon } from "../../components/ui/SourceIcon";
import { SOURCE_DEEZER, SOURCE_YOUTUBE_MUSIC } from "../../lib/constants";

interface IconProps {
  size?: number;
}

const PROVIDER_ICONS: Record<string, ComponentType<IconProps>> = {
  [SOURCE_YOUTUBE_MUSIC]: YouTubeMusicIcon,
  [SOURCE_DEEZER]: DeezerIcon,
};

function DefaultIcon({ size = 28 }: IconProps) {
  return <Compass size={size} />;
}

export function getExploreProviderIcon(providerId: string): ComponentType<IconProps> {
  return PROVIDER_ICONS[providerId] ?? DefaultIcon;
}

export function getExploreProviderSubtitle(displayName: string): string {
  return `Discover music from ${displayName}`;
}
