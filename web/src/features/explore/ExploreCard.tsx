import { cn } from "@ui";
import type { LucideIcon } from "lucide-react";
import { Disc3, ListMusic, Maximize2, Mic2, Music2, Video } from "lucide-react";
import type { ExploreItemOut } from "../../api/explore";
import { useSourceCatalog } from "../../contexts/SourceCatalogContext";
import { safeImageUrl } from "../../lib/urls";
import { cleanSubtitle } from "./itemMeta";

const typeIcons = {
  album: Disc3,
  playlist: ListMusic,
  artist: Mic2,
  song: Music2,
  video: Video,
} as const satisfies Record<ExploreItemOut["item_type"], LucideIcon>;

interface ExploreCardProps {
  item: ExploreItemOut;
  onSelect: (item: ExploreItemOut) => void;
  /** `rail` keeps a fixed card width for horizontal scrolling; `grid` fills its column. */
  layout?: "rail" | "grid";
}

export function ExploreCard({ item, onSelect, layout = "rail" }: ExploreCardProps) {
  const sourceCatalog = useSourceCatalog();
  const ItemIcon = typeIcons[item.item_type] ?? Music2;
  const thumbnail = safeImageUrl(item.thumbnail_url);
  const subtitle = cleanSubtitle(item, sourceCatalog);

  return (
    <button
      type="button"
      onClick={() => onSelect(item)}
      className={cn(
        "group flex flex-col gap-2 rounded-lg p-2 text-left transition-colors duration-fast hover:bg-bg-muted focus-ring",
        layout === "grid" ? "w-full" : "w-40 shrink-0 sm:w-44",
      )}
    >
      <div className="relative aspect-square w-full overflow-hidden rounded-lg bg-bg-muted shadow-sm">
        {thumbnail ? (
          <img
            src={thumbnail}
            alt=""
            className="h-full w-full object-cover transition-transform duration-base group-hover:scale-105"
            loading="lazy"
          />
        ) : (
          <div className="flex h-full w-full items-center justify-center text-fg-subtle">
            <ItemIcon size={40} />
          </div>
        )}

        <div className="absolute inset-0 flex items-center justify-center bg-overlay-scrim/40 opacity-0 transition-opacity duration-base group-hover:opacity-100 group-focus-visible:opacity-100">
          <span className="flex h-12 w-12 items-center justify-center rounded-full bg-fg text-bg-app shadow-lg">
            <Maximize2 size={18} />
          </span>
        </div>
      </div>

      <div className="flex min-w-0 flex-col gap-0.5">
        <span className="truncate text-sm font-semibold text-fg">{item.title}</span>
        {subtitle ? <span className="truncate text-xs text-fg-muted">{subtitle}</span> : null}
      </div>
    </button>
  );
}
