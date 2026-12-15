import { useQuery } from "@tanstack/react-query";
import { QUERY_KEYS } from "../api/query-keys";
import { systemInfoAPI } from "../api/system";

/**
 * Sidebar version/repository: a plain query behind the same silent
 * failure contract as before - an unreachable API renders nothing.
 */
export function useVersion() {
  const { data } = useQuery({
    queryKey: QUERY_KEYS.systemVersion,
    queryFn: ({ signal }) => systemInfoAPI.getVersion(signal),
  });

  return {
    version: data?.version ?? null,
    repositoryUrl: data?.repository_url ?? null,
  };
}
