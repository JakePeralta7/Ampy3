import type { MoodCategoryOut } from "../../api/explore";
import { safeImageUrl } from "../../lib/urls";

interface MoodGridProps {
  moods: MoodCategoryOut[];
  selectedMoodId: string | null;
  onSelect: (moodId: string | null) => void;
  isCompact?: boolean;
}

const gradients = [
  "from-accent-500 to-accent-700",
  "from-success-500 to-success-600",
  "from-warning-500 to-warning-700",
  "from-danger-500 to-danger-600",
  "from-accent-600 to-accent-700",
  "from-success-500 to-accent-600",
  "from-warning-500 to-danger-600",
  "from-accent-500 to-success-600",
  "from-danger-500 to-accent-700",
  "from-warning-700 to-danger-500",
];

function gradientFor(name: string): string {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = (hash * 31 + name.charCodeAt(i)) >>> 0;
  }
  return gradients[hash % gradients.length];
}

export function MoodGrid({ moods, selectedMoodId, onSelect, isCompact }: MoodGridProps) {
  if (moods.length === 0) return null;

  if (isCompact) {
    return (
      <div className="flex flex-wrap items-center gap-2">
        {moods.map((mood) => {
          const selected = mood.id === selectedMoodId;
          return (
            <button
              type="button"
              key={mood.id}
              onClick={() => onSelect(selected ? null : mood.id)}
              className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                selected
                  ? "border-accent-500 bg-accent-500 text-accent-fg"
                  : "border-border bg-bg-surface text-fg-muted hover:border-accent-500 hover:text-fg"
              }`}
            >
              {mood.name}
            </button>
          );
        })}
      </div>
    );
  }

  return (
    <section>
      <h2 className="mb-4 text-section-title text-fg">Moods & Genres</h2>
      <div className="flex flex-wrap gap-3">
        {moods.map((mood) => {
          const selected = mood.id === selectedMoodId;
          const icon = safeImageUrl(mood.icon);
          return (
            <button
              type="button"
              key={mood.id}
              onClick={() => onSelect(selected ? null : mood.id)}
              className={`relative flex h-24 w-40 shrink-0 flex-col justify-end overflow-hidden rounded-lg bg-gradient-to-br p-3 text-left text-overlay-fg transition-transform duration-fast hover:scale-[1.02] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-focus ${gradientFor(
                mood.name,
              )} ${selected ? "ring-2 ring-accent-500 ring-offset-2 ring-offset-bg-app" : ""}`}
            >
              {icon && (
                <img
                  src={icon}
                  alt=""
                  className="absolute inset-0 h-full w-full object-cover opacity-30"
                />
              )}
              <span className="absolute inset-0 bg-gradient-to-t from-overlay-scrim/50 to-transparent" />
              <span className="relative text-sm font-semibold drop-shadow-sm">{mood.name}</span>
              {mood.playlist_count != null && (
                <span className="relative text-xs text-overlay-fg/80">
                  {mood.playlist_count} playlists
                </span>
              )}
            </button>
          );
        })}
      </div>
    </section>
  );
}
