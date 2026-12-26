/**
 * Source registry metadata (GET /v1/sources/).
 *
 * Every consumer reads the shared TanStack Query cache directly. The query
 * is enabled only once the auth probe resolves on a non-public route, and
 * the selector maps an absent catalog to a stable empty list so labels can
 * keep their fallbacks until the first load resolves.
 */

import { useQuery } from "@tanstack/react-query";
import { useLocation } from "react-router-dom";
import { QUERY_KEYS } from "../api/query-keys";
import { settingsAPI } from "../api/settings";
import { useAuth } from "../contexts/AuthContext";
import type { SourceInfoLike } from "../lib/presentation";

const EMPTY_CATALOG: readonly SourceInfoLike[] = [];

/** Whether the catalog query may run for this route/auth state. */
export function shouldLoadSourceCatalog({
  pathname,
  user,
  loading,
}: {
  pathname: string;
  user: unknown;
  loading: boolean;
}): boolean {
  const isPublicRoute = pathname.startsWith("/login") || pathname.startsWith("/setup");
  return !isPublicRoute && !loading && Boolean(user);
}

/** Map query data (including undefined) to the consumer-facing catalog. */
export function selectSourceCatalog(
  data: readonly SourceInfoLike[] | undefined,
): readonly SourceInfoLike[] {
  return data ?? EMPTY_CATALOG;
}

export function useSourceCatalog(): readonly SourceInfoLike[] {
  const { pathname } = useLocation();
  const { user, loading } = useAuth();
  const { data } = useQuery({
    queryKey: QUERY_KEYS.sources,
    queryFn: () => settingsAPI.listSources(),
    staleTime: 5 * 60_000,
    enabled: shouldLoadSourceCatalog({ pathname, user, loading }),
    select: selectSourceCatalog,
  });
  return data ?? EMPTY_CATALOG;
}
