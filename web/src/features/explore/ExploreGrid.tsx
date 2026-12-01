import type { ExploreItemOut } from "../../api/explore";
import { ExploreCard } from "./ExploreCard";
import { uniqueItems } from "./itemMeta";

interface ExploreGridProps {
  items: ExploreItemOut[];
  onSelect: (item: ExploreItemOut) => void;
}

/** Responsive grid for search results and mood playlists. */
export function ExploreGrid({ items, onSelect }: ExploreGridProps) {
  return (
    <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
      {uniqueItems(items).map((item) => (
        <ExploreCard key={item.id} item={item} onSelect={onSelect} layout="grid" />
      ))}
    </div>
  );
}
