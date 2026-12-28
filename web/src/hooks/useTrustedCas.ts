/** Trusted CA certificate queries and mutations. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { QUERY_KEYS } from "../api/query-keys";
import { type TrustedCACreateInput, trustedCasAPI } from "../api/trusted-cas";

function useInvalidateTrustedCas() {
  const queryClient = useQueryClient();
  return () => {
    void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.trustedCas });
  };
}

export function useTrustedCAs() {
  return useQuery({
    queryKey: QUERY_KEYS.trustedCas,
    queryFn: ({ signal }) => trustedCasAPI.list(signal),
  });
}

export function useTrustedCADetail(id: number | null) {
  return useQuery({
    queryKey: QUERY_KEYS.trustedCaDetail(id ?? 0),
    queryFn: ({ signal }) => trustedCasAPI.get(id as number, signal),
    enabled: id !== null,
  });
}

export function useCreateTrustedCA() {
  const invalidate = useInvalidateTrustedCas();
  return useMutation({
    mutationFn: (input: TrustedCACreateInput) => trustedCasAPI.create(input),
    onSuccess: invalidate,
  });
}

export function useDeleteTrustedCA() {
  const invalidate = useInvalidateTrustedCas();
  return useMutation({
    mutationFn: (id: number) => trustedCasAPI.remove(id),
    onSuccess: invalidate,
  });
}
