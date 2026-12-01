import {
  Button,
  EmptyState,
  ErrorState,
  Input,
  PageHeader,
  PageLayout,
  UpdateTimestamp,
} from "@ui";
import { Loader2, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useState } from "react";
import type { ExploreItemOut } from "../../api/explore";
import { settingsAPI } from "../../api/settings";
import { DeezerIcon, YouTubeMusicIcon } from "../../components/ui/SourceIcon";
import { useExplore } from "../../hooks/useExplore";
import { SOURCE_YOUTUBE_MUSIC } from "../../lib/constants";
import { AuthNotice } from "./AuthNotice";
import { ExploreGrid } from "./ExploreGrid";
import { ExploreHero } from "./ExploreHero";
import { ExploreSection } from "./ExploreSection";
import { ExploreSkeleton } from "./ExploreSkeleton";
import { uniqueItems } from "./itemMeta";
import { MoodGrid } from "./MoodGrid";
import { SourcePlaylistModal } from "./SourcePlaylistModal";

/** Mood collections can return hundreds of playlists; reveal them in pages. */
const MOOD_PAGE_SIZE = 60;

export function ExploreView({
  provider,
  title,
  subtitle,
}: {
  provider: string;
  title: string;
  subtitle: string;
}) {
  const {
    moods,
    moodPlaylists,
    selectedMoodId,
    home,
    charts,
    providers,
    searchResults,
    searchQuery,
    searching,
    loading,
    refreshing,
    error,
    lastUpdated,
    selectMood,
    runSearch,
    clearSearch,
    refresh,
  } = useExplore({ initialProvider: provider });

  const [query, setQuery] = useState("");
  const [selectedItem, setSelectedItem] = useState<ExploreItemOut | null>(null);
  const [ytmusicAuthSet, setYtmusicAuthSet] = useState(true);
  const [authNoticeDismissed, setAuthNoticeDismissed] = useState(false);
  const [visibleMoodCount, setVisibleMoodCount] = useState(MOOD_PAGE_SIZE);

  useEffect(() => {
    let cancelled = false;
    settingsAPI
      .getSettings()
      .then((settings) => {
        if (!cancelled) setYtmusicAuthSet(settings.ytmusic_auth_set);
      })
      .catch(() => {
        if (!cancelled) setYtmusicAuthSet(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    if (query.trim()) runSearch(query);
  };

  const handleClearSearch = () => {
    setQuery("");
    clearSearch();
  };

  const handleSelectMood = (moodId: string | null) => {
    setVisibleMoodCount(MOOD_PAGE_SIZE);
    selectMood(moodId);
  };

  const currentProvider = providers.find(
    (providerOption) => providerOption.provider_id === provider,
  );
  const showAuthNotice =
    provider === SOURCE_YOUTUBE_MUSIC &&
    Boolean(currentProvider?.auth_required) &&
    !ytmusicAuthSet &&
    !authNoticeDismissed;

  const selectedMood = moods?.find((mood) => mood.id === selectedMoodId) ?? null;
  const uniqueMoodPlaylists = moodPlaylists ? uniqueItems(moodPlaylists) : null;

  const heroItem =
    home?.sections
      .flatMap((section) => section.items)
      .find((item) => item.item_type === "playlist") ??
    charts?.top_songs[0] ??
    home?.sections[0]?.items[0];
  const heroId = heroItem?.id;
  const withoutHero = (items: ExploreItemOut[]) =>
    heroId ? items.filter((item) => item.id !== heroId) : items;

  const chartSections: { title: string; items: ExploreItemOut[] }[] = [];
  if (charts?.top_songs.length) {
    chartSections.push({ title: "Top Songs", items: withoutHero(charts.top_songs) });
  }
  if (charts?.top_artists.length) {
    chartSections.push({ title: "Top Artists", items: withoutHero(charts.top_artists) });
  }
  if (charts?.top_videos.length) {
    chartSections.push({ title: "Top Videos", items: withoutHero(charts.top_videos) });
  }

  const homeSections = home?.sections.map((section) => ({
    ...section,
    items: withoutHero(section.items),
  }));

  const initialLoading = loading && !moods && !home && !charts && searchResults === null;
  const isSearchMode = searching || searchResults !== null;
  const isBrowseEmpty =
    !heroItem && !moods?.length && chartSections.length === 0 && !homeSections?.length;

  return (
    <PageLayout
      title={title}
      subtitle={subtitle}
      icon={provider === "deezer" ? <DeezerIcon size={28} /> : <YouTubeMusicIcon size={28} />}
      actions={
        <div className="flex items-center gap-3">
          <UpdateTimestamp
            lastUpdated={lastUpdated}
            className="hidden text-caption text-fg-faint sm:inline"
          />
          <Button
            onClick={refresh}
            icon={<RefreshCw size={14} />}
            variant="secondary"
            size="sm"
            loading={refreshing}
          >
            Refresh
          </Button>
        </div>
      }
    >
      <div className="flex flex-col gap-8">
        <form onSubmit={handleSubmit} className="flex flex-col gap-2 sm:flex-row">
          <div className="relative min-w-0 sm:flex-1">
            <Search
              size={16}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-fg-subtle"
            />
            <Input
              aria-label="Search playlists"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="Search playlists…"
              className="pl-9"
            />
          </div>
          <div className="flex gap-2">
            <Button type="submit" disabled={!query.trim()}>
              Search
            </Button>
            {searchQuery || query ? (
              <Button
                type="button"
                variant="secondary"
                onClick={handleClearSearch}
                icon={<X size={14} />}
              >
                Clear
              </Button>
            ) : null}
          </div>
        </form>

        {error ? <ErrorState error={error} onRetry={refresh} /> : null}

        {showAuthNotice ? <AuthNotice onDismiss={() => setAuthNoticeDismissed(true)} /> : null}

        {initialLoading ? (
          <ExploreSkeleton />
        ) : searching ? (
          <div
            role="status"
            aria-live="polite"
            className="flex items-center gap-2 text-sm text-fg-muted"
          >
            <Loader2 size={16} className="animate-spin" />
            Searching…
          </div>
        ) : isSearchMode ? (
          searchResults && searchResults.length > 0 ? (
            <section className="flex flex-col gap-4">
              <PageHeader
                title={`Results for “${searchQuery}”`}
                description={`${searchResults.length} playlist${
                  searchResults.length === 1 ? "" : "s"
                }`}
              />
              <ExploreGrid items={searchResults} onSelect={setSelectedItem} />
            </section>
          ) : (
            <EmptyState
              title="No playlists found"
              description={`Nothing on ${title} matched “${searchQuery}”.`}
              action={
                <Button type="button" variant="secondary" size="sm" onClick={handleClearSearch}>
                  Clear search
                </Button>
              }
            />
          )
        ) : selectedMoodId ? (
          <section className="flex flex-col gap-4">
            <PageHeader
              title={selectedMood ? `${selectedMood.name} playlists` : "Mood playlists"}
              description={
                uniqueMoodPlaylists
                  ? `${uniqueMoodPlaylists.length} playlist${
                      uniqueMoodPlaylists.length === 1 ? "" : "s"
                    }`
                  : undefined
              }
              actions={
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  onClick={() => handleSelectMood(null)}
                >
                  Back to browse
                </Button>
              }
            />
            <MoodGrid
              moods={moods ?? []}
              selectedMoodId={selectedMoodId}
              onSelect={handleSelectMood}
              isCompact
            />
            {uniqueMoodPlaylists === null ? (
              <div role="status" className="flex items-center gap-2 text-sm text-fg-muted">
                <Loader2 size={16} className="animate-spin" />
                Loading playlists…
              </div>
            ) : uniqueMoodPlaylists.length > 0 ? (
              <>
                <ExploreGrid
                  items={uniqueMoodPlaylists.slice(0, visibleMoodCount)}
                  onSelect={setSelectedItem}
                />
                {visibleMoodCount < uniqueMoodPlaylists.length ? (
                  <div className="flex justify-center">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      onClick={() => setVisibleMoodCount((count) => count + MOOD_PAGE_SIZE)}
                    >
                      Show more ({uniqueMoodPlaylists.length - visibleMoodCount} remaining)
                    </Button>
                  </div>
                ) : null}
              </>
            ) : (
              <EmptyState
                title="No playlists here yet"
                description={`Nothing on ${title} matched this mood or genre.`}
                action={
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    onClick={() => handleSelectMood(null)}
                  >
                    Browse all moods
                  </Button>
                }
              />
            )}
          </section>
        ) : (
          <>
            {heroItem ? <ExploreHero item={heroItem} onSelect={setSelectedItem} /> : null}

            {moods && moods.length > 0 ? (
              <MoodGrid moods={moods} selectedMoodId={selectedMoodId} onSelect={handleSelectMood} />
            ) : null}

            {chartSections.map((section) => (
              <ExploreSection
                key={section.title}
                title={section.title}
                items={section.items}
                onSelect={setSelectedItem}
              />
            ))}

            {homeSections?.map((section) => (
              <ExploreSection
                key={section.title}
                title={section.title}
                items={section.items}
                onSelect={setSelectedItem}
                seeAllLink={section.see_all_link}
              />
            ))}

            {!heroItem && chartSections.length === 0 && !homeSections?.length && moods?.length ? (
              <p className="text-sm text-fg-muted">
                Charts and featured playlists are unavailable right now. Search or pick a mood to
                keep browsing.
              </p>
            ) : null}

            {isBrowseEmpty ? (
              <EmptyState
                title="Nothing to browse yet"
                description={`${title} did not return any charts, moods or featured playlists.`}
                action={
                  <Button type="button" variant="secondary" size="sm" onClick={refresh}>
                    Try again
                  </Button>
                }
              />
            ) : null}
          </>
        )}
      </div>

      <SourcePlaylistModal
        item={selectedItem}
        isOpen={selectedItem !== null}
        onClose={() => setSelectedItem(null)}
        onSyncCreated={refresh}
      />
    </PageLayout>
  );
}
