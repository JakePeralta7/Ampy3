import { ArrowUpRight } from "lucide-react";
import type { ExploreItemOut } from "../../api/explore";
import { useSourceCatalog } from "../../contexts/SourceCatalogContext";
import { safeImageUrl } from "../../lib/urls";
import { cleanSubtitle, itemTypeLabel } from "./itemMeta";

interface ExploreHeroProps {
  item: ExploreItemOut;
  onSelect: (item: ExploreItemOut) => void;
}

export function ExploreHero({ item, onSelect }: ExploreHeroProps) {
  const sourceCatalog = useSourceCatalog();
  const thumbnail = safeImageUrl(item.thumbnail_url);
  const subtitle = cleanSubtitle(item, sourceCatalog);

  return (
    <button
      type="button"
      onClick={() => onSelect(item)}
      className="group relative block w-full overflow-hidden rounded-xl text-left shadow-md focus-ring"
    >
      <div className="relative aspect-video w-full overflow-hidden sm:aspect-auto sm:h-80 lg:h-96">
        {thumbnail ? (
          <img
            src={thumbnail}
            alt=""
            className="h-full w-full object-cover transition-transform duration-base group-hover:scale-105"
          />
        ) : (
          <div className="h-full w-full bg-gradient-to-br from-accent-600 to-accent-700" />
        )}
      </div>

      <div className="absolute inset-0 bg-gradient-to-t from-overlay-scrim/85 via-overlay-scrim/35 to-transparent" />

      <div className="absolute inset-x-0 bottom-0 flex items-end justify-between gap-3 p-4 sm:gap-4 sm:p-6">
        <div className="min-w-0">
          <span className="mb-2 inline-block rounded-md bg-overlay-fg/20 px-2 py-0.5 text-caption font-medium uppercase tracking-wider text-overlay-fg backdrop-blur-sm">
            {itemTypeLabel(item.item_type)}
          </span>
          <h2 className="line-clamp-2 text-page-title text-overlay-fg">{item.title}</h2>
          {subtitle ? (
            <p className="line-clamp-1 text-small text-overlay-fg/80">{subtitle}</p>
          ) : null}
        </div>
        <span className="inline-flex shrink-0 items-center gap-2 rounded-lg bg-overlay-fg/20 px-3 py-1.5 text-xs font-semibold text-overlay-fg backdrop-blur-sm transition-colors duration-fast group-hover:bg-overlay-fg/30 sm:px-4 sm:py-2 sm:text-sm">
          View details
          <ArrowUpRight size={16} />
        </span>
      </div>
    </button>
  );
}
