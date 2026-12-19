/**
 * Source registry metadata (GET /v1/sources/).
 *
 * Consumer components pass the result to lib/presentation so display
 * names come from the backend registry instead of a mirrored frontend map.
 * The query is cached by key, so calling the hook in several authenticated
 * features still fetches once.
 */

import { useQuery } from "@tanstack/react-query";
import { QUERY_KEYS } from "../api/query-keys";
import { settingsAPI } from "../api/settings";

export function useSourceCatalog() {
  return useQuery({
    queryKey: QUERY_KEYS.sources,
    queryFn: () => settingsAPI.listSources(),
    staleTime: 5 * 60_000,
  });
}
