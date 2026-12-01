import { PageHeader, ScrollRow } from "@ui";
import { ArrowUpRight } from "lucide-react";
import type { ExploreItemOut } from "../../api/explore";
import { isSafeHttpUrl } from "../../lib/urls";
import { ExploreCard } from "./ExploreCard";
import { uniqueItems } from "./itemMeta";

interface ExploreSectionProps {
  title: string;
  items: ExploreItemOut[];
  onSelect: (item: ExploreItemOut) => void;
  seeAllLink?: string | null;
}

export function ExploreSection({ title, items, onSelect, seeAllLink }: ExploreSectionProps) {
  if (items.length === 0) return null;
  const safeSeeAllLink = isSafeHttpUrl(seeAllLink) ? seeAllLink : null;

  return (
    <section>
      <PageHeader
        title={title}
        className="mb-4"
        actions={
          safeSeeAllLink ? (
            <a
              href={safeSeeAllLink}
              target="_blank"
              rel="noopener noreferrer"
              className="group inline-flex items-center gap-1 rounded-sm text-sm font-medium text-fg-muted transition-colors duration-fast hover:text-accent-500 focus-ring"
            >
              View all
              <ArrowUpRight
                size={14}
                className="transition-transform duration-fast group-hover:-translate-y-0.5 group-hover:translate-x-0.5"
              />
            </a>
          ) : null
        }
      />
      <ScrollRow label={title}>
        {uniqueItems(items).map((item) => (
          <ExploreCard key={item.id} item={item} onSelect={onSelect} />
        ))}
      </ScrollRow>
    </section>
  );
}
