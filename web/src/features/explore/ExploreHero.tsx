import { ArrowUpRight } from "lucide-react";
import type { ExploreItemOut } from "../../api/explore";
import { safeImageUrl } from "../../lib/urls";
import { itemTypeLabel } from "./ExploreCard";

interface ExploreHeroProps {
  item: ExploreItemOut;
  onSelect: (item: ExploreItemOut) => void;
}

export function ExploreHero({ item, onSelect }: ExploreHeroProps) {
  const thumbnail = safeImageUrl(item.thumbnail_url);

  return (
    <button
      type="button"
      onClick={() => onSelect(item)}
      className="group relative block w-full overflow-hidden rounded-xl text-left shadow-md focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-focus focus-visible:ring-offset-2 focus-visible:ring-offset-bg-app"
    >
      <div className="relative aspect-[21/9] w-full sm:aspect-[24/9]">
        {thumbnail ? (
          <img
            src={thumbnail}
            alt={item.title}
            className="h-full w-full object-cover transition-transform duration-base group-hover:scale-105"
          />
        ) : (
          <div className="h-full w-full bg-gradient-to-br from-accent-600 to-accent-700" />
        )}
      </div>

      <div className="absolute inset-0 bg-gradient-to-t from-overlay-scrim/80 via-overlay-scrim/30 to-transparent" />

      <div className="absolute inset-x-0 bottom-0 flex items-end justify-between gap-4 p-6">
        <div className="min-w-0">
          <span className="mb-2 inline-block rounded-md bg-overlay-fg/20 px-2 py-0.5 text-caption font-medium uppercase tracking-wider text-overlay-fg backdrop-blur-sm">
            {itemTypeLabel(item.item_type)}
          </span>
          <h2 className="truncate text-page-title text-overlay-fg">{item.title}</h2>
          {item.subtitle && (
            <p className="mt-1 truncate text-sm text-overlay-fg/80">{item.subtitle}</p>
          )}
        </div>
        <span className="hidden shrink-0 items-center gap-2 rounded-lg bg-overlay-fg/20 px-4 py-2 text-sm font-semibold text-overlay-fg backdrop-blur-sm transition-colors duration-fast group-hover:bg-overlay-fg/30 sm:inline-flex">
          Explore
          <ArrowUpRight size={16} />
        </span>
      </div>
    </button>
  );
}
