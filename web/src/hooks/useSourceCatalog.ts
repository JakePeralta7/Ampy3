/**
 * Source registry metadata (GET /v1/sources/).
 *
 * Owned by SourceCatalogProvider (contexts/SourceCatalogContext), which
 * mounts it once in the app layout and shares the result with every
 * consumer. The query is cached by key, so remounts reuse the same fetch.
 */

import { useQuery } from "@tanstack/react-query";
import { QUERY_KEYS } from "../api/query-keys";
import { settingsAPI } from "../api/settings";

export function useSourceCatalog(enabled = true) {
  return useQuery({
    queryKey: QUERY_KEYS.sources,
    queryFn: () => settingsAPI.listSources(),
    staleTime: 5 * 60_000,
    enabled,
  });
}
