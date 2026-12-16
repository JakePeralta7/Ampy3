import { useQuery } from "@tanstack/react-query";
import { oidcAPI } from "../api/oidc";
import { QUERY_KEYS } from "../api/query-keys";

/**
 * Public OIDC config probe for the login page. Loading and failure both
 * resolve to disabled so the existing Plex sign-in is the untouched
 * fallback; retry false gives a single attempt (same one-shot contract as
 * the setup probes) and the suppressed 401 never emits the auth bounce.
 */
export function useOidcConfig() {
  const { data } = useQuery({
    queryKey: QUERY_KEYS.oidcConfig,
    queryFn: ({ signal }) => oidcAPI.getConfig(signal),
    retry: false,
  });

  return { enabled: data?.enabled === true };
}
