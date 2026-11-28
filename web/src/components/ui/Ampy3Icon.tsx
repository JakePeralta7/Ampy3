import { ICONS } from "../../lib/icons";

interface Ampy3IconProps {
  size?: number;
  className?: string;
}

export function Ampy3Icon({ size = 56, className = "" }: Ampy3IconProps) {
  return (
    <img
      src={ICONS.ampy3}
      alt="Ampy3"
      width={size}
      height={size}
      className={`shrink-0 ${className}`}
    />
  );
}
