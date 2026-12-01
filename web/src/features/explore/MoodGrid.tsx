import { cn, PageHeader, ScrollRow } from "@ui";
import { Music2 } from "lucide-react";
import type { MoodCategoryOut } from "../../api/explore";
import { safeImageUrl } from "../../lib/urls";

interface MoodGridProps {
  moods: MoodCategoryOut[];
  selectedMoodId: string | null;
  onSelect: (moodId: string | null) => void;
  isCompact?: boolean;
}

export function MoodGrid({ moods, selectedMoodId, onSelect, isCompact }: MoodGridProps) {
  if (moods.length === 0) return null;

  if (isCompact) {
    return (
      <fieldset
        aria-label="Filter playlists by mood or genre"
        className="m-0 flex flex-wrap items-center gap-2 border-0 p-0"
      >
        {moods.map((mood) => {
          const selected = mood.id === selectedMoodId;
          return (
            <button
              type="button"
              key={mood.id}
              aria-pressed={selected}
              onClick={() => onSelect(selected ? null : mood.id)}
              className={cn(
                "rounded-full border px-3 py-1 text-xs font-medium transition-colors duration-fast focus-ring",
                selected
                  ? "border-accent-500 bg-accent-500 text-accent-fg"
                  : "border-border bg-bg-surface text-fg-muted hover:border-accent-500 hover:text-fg",
              )}
            >
              {mood.name}
            </button>
          );
        })}
      </fieldset>
    );
  }

  return (
    <section>
      <PageHeader title="Moods & Genres" className="mb-4" />
      <ScrollRow label="Moods and genres" gap="sm">
        {moods.map((mood) => {
          const selected = mood.id === selectedMoodId;
          const icon = safeImageUrl(mood.icon);
          return (
            <button
              type="button"
              key={mood.id}
              aria-pressed={selected}
              onClick={() => onSelect(selected ? null : mood.id)}
              className={cn(
                "flex h-24 w-40 flex-col justify-end rounded-lg border p-3 text-left transition-colors duration-fast focus-ring",
                selected
                  ? "border-accent-500 bg-accent-50 hover:bg-accent-100"
                  : "border-border bg-bg-surface hover:border-border-strong hover:bg-bg-muted",
              )}
            >
              {icon ? (
                <img
                  src={icon}
                  alt=""
                  loading="lazy"
                  className="mb-auto h-6 w-6 rounded-sm object-cover"
                />
              ) : (
                <Music2 size={16} aria-hidden="true" className="mb-auto text-fg-subtle" />
              )}
              <span className="line-clamp-2 text-sm font-semibold text-fg">{mood.name}</span>
              {mood.playlist_count != null ? (
                <span className="text-caption text-fg-faint">{mood.playlist_count} playlists</span>
              ) : null}
            </button>
          );
        })}
      </ScrollRow>
    </section>
  );
}
