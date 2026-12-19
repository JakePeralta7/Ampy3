/**
 * Source registry metadata (GET /v1/sources/).
 *
 * Mounted once by the app layout (disabled on the public login/setup
 * routes). The result feeds lib/presentation, so every consumer resolves
 * display names from the backend registry instead of a mirrored frontend
 * map. The query is cached by key, so remounts reuse the same fetch.
 */

import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { QUERY_KEYS } from "../api/query-keys";
import { settingsAPI } from "../api/settings";
import { setSourceCatalog } from "../lib/presentation";

export function useSourceCatalog(enabled = true) {
  const query = useQuery({
    queryKey: QUERY_KEYS.sources,
    queryFn: () => settingsAPI.listSources(),
    staleTime: 5 * 60_000,
    enabled,
  });

  useEffect(() => {
    if (query.data) setSourceCatalog(query.data);
  }, [query.data]);

  return query;
}
