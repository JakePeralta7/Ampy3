import { type UseQueryResult, useQuery } from "@tanstack/react-query";
import { EmptyState, ErrorState, PageLayout, Skeleton } from "@ui";
import { Compass } from "lucide-react";
import { Navigate, useParams } from "react-router-dom";
import { exploreAPI } from "../api/explore";
import { QUERY_KEYS } from "../api/query-keys";
import { ExploreView } from "../features/explore/ExploreView";
import { getExploreProviderSubtitle } from "../features/explore/providerMeta";

function ExploreLoading() {
  return (
    <PageLayout title="Explore" subtitle="Discover music" icon={<Compass size={28} />}>
      <div className="space-y-4" aria-hidden="true">
        <Skeleton className="h-10 max-w-md" />
        <Skeleton className="h-40" />
      </div>
    </PageLayout>
  );
}

function useExploreProviders() {
  return useQuery({
    queryKey: QUERY_KEYS.exploreProviders,
    queryFn: ({ signal }) => exploreAPI.listProviders(signal),
  });
}

function ExploreProvidersError({
  query,
}: {
  query: UseQueryResult<Awaited<ReturnType<typeof exploreAPI.listProviders>>>;
}) {
  return (
    <PageLayout title="Explore" subtitle="Discover music" icon={<Compass size={28} />}>
      <ErrorState
        title="Couldn't load Explore providers"
        error={query.error}
        onRetry={() => void query.refetch()}
      />
    </PageLayout>
  );
}

/** /explore defaults to the first registered provider, never a hardcoded ID. */
export function ExploreDefaultRedirect() {
  const providersQuery = useExploreProviders();

  if (providersQuery.isLoading) return <ExploreLoading />;
  if (providersQuery.isError) return <ExploreProvidersError query={providersQuery} />;

  const firstProvider = providersQuery.data?.[0];
  if (firstProvider) {
    return <Navigate to={encodeURIComponent(firstProvider.provider_id)} replace />;
  }

  return (
    <PageLayout title="Explore" subtitle="Discover music" icon={<Compass size={28} />}>
      <EmptyState
        title="No explore providers available"
        description="No music discovery providers are currently registered."
      />
    </PageLayout>
  );
}

// /explore/ytmusic was the original hardcoded YouTube Music route; the
// provider ID itself is youtube_music, so keep the old URL working.
const LEGACY_PROVIDER_ALIASES: Record<string, string> = {
  ytmusic: "youtube_music",
};

export function ExploreProviderPage() {
  const { providerId: rawProviderId = "" } = useParams();
  const providerId = LEGACY_PROVIDER_ALIASES[rawProviderId] ?? rawProviderId;
  const providersQuery = useExploreProviders();

  if (rawProviderId !== providerId) {
    return <Navigate to={`/explore/${encodeURIComponent(providerId)}`} replace />;
  }
  if (providersQuery.isLoading) return <ExploreLoading />;
  if (providersQuery.isError) return <ExploreProvidersError query={providersQuery} />;

  const provider = providersQuery.data?.find((entry) => entry.provider_id === providerId);
  if (!provider) {
    return (
      <PageLayout title="Explore" subtitle="Discover music" icon={<Compass size={28} />}>
        <EmptyState
          title="Explore provider not found"
          description={`No provider is registered for "${providerId}".`}
        />
      </PageLayout>
    );
  }

  return (
    <ExploreView
      key={provider.provider_id}
      provider={provider.provider_id}
      title={provider.display_name}
      subtitle={getExploreProviderSubtitle(provider.display_name)}
    />
  );
}
