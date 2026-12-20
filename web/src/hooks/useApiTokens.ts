/** API-token queries and mutations (owner-session management only). */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { QUERY_KEYS } from "../api/query-keys";
import { type ApiTokenCreateInput, type ApiTokenRotateInput, apiTokensAPI } from "../api/tokens";

function useInvalidateTokens() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.apiTokens });
  };
}

export function useApiTokens() {
  return useQuery({
    queryKey: QUERY_KEYS.apiTokens,
    queryFn: ({ signal }) => apiTokensAPI.list(signal),
  });
}

export function useCreateApiToken() {
  const invalidate = useInvalidateTokens();
  return useMutation({
    mutationFn: (input: ApiTokenCreateInput) => apiTokensAPI.create(input),
    onSuccess: invalidate,
  });
}

export function useRotateApiToken() {
  const invalidate = useInvalidateTokens();
  return useMutation({
    mutationFn: ({ tokenId, input }: { tokenId: number; input?: ApiTokenRotateInput }) =>
      apiTokensAPI.rotate(tokenId, input),
    onSuccess: invalidate,
  });
}

export function useRevokeApiToken() {
  const invalidate = useInvalidateTokens();
  return useMutation({
    mutationFn: (tokenId: number) => apiTokensAPI.revoke(tokenId),
    onSuccess: invalidate,
  });
}
