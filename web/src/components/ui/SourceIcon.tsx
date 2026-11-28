import { ICONS } from "../../lib/icons";

interface SourceIconProps {
  size?: number;
}

export function YouTubeMusicIcon({ size = 28 }: SourceIconProps) {
  return (
    <img src={ICONS.ytmusic} alt="YouTube Music" width={size} height={size} className="shrink-0" />
  );
}

export function DeezerIcon({ size = 28 }: SourceIconProps) {
  return <img src={ICONS.deezer} alt="Deezer" width={size} height={size} className="shrink-0" />;
}
