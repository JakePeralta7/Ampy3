/**
 * Integration metadata, per-target connection and managed-task queries plus
 * the connection mutation set. One cache-key family owns the integration
 * surface; every connection write invalidates it so revisions, banners and
 * task lists refresh together.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  type IntegrationConnection,
  type IntegrationConnectionTestRequest,
  type IntegrationConnectionUpdate,
  type IntegrationPushSelection,
  type IntegrationResolveRequest,
  integrationsAPI,
} from "../api/integrations";
import { QUERY_KEYS } from "../api/query-keys";

export function useIntegrations() {
  return useQuery({
    queryKey: QUERY_KEYS.integrations,
    queryFn: ({ signal }) => integrationsAPI.listIntegrations(signal),
  });
}

export function useIntegrationConnections(integrationId: string) {
  return useQuery({
    queryKey: QUERY_KEYS.integrationConnections(integrationId),
    queryFn: ({ signal }) => integrationsAPI.listConnections(integrationId, signal),
  });
}

export function useManagedTasks(
  integrationId: string,
  targetId: string,
  options: { enabled?: boolean; state?: string | null } = {},
) {
  const { enabled = true, state = null } = options;
  return useQuery({
    queryKey: QUERY_KEYS.integrationTasks(integrationId, targetId, state),
    queryFn: ({ signal }) =>
      integrationsAPI.listManagedTasks(integrationId, targetId, state, signal),
    enabled,
  });
}

export function useIntegrationConnectionMutations(integrationId: string) {
  const queryClient = useQueryClient();
  const connectionsKey = QUERY_KEYS.integrationConnections(integrationId);

  const invalidateConnections = async () => {
    await queryClient.invalidateQueries({ queryKey: connectionsKey });
  };

  const save = useMutation({
    mutationFn: ({ targetId, body }: { targetId: string; body: IntegrationConnectionUpdate }) =>
      integrationsAPI.saveConnection(integrationId, targetId, body),
    onSuccess: (updated, variables) => {
      queryClient.setQueryData<IntegrationConnection[]>(connectionsKey, (current) =>
        current?.map((row) =>
          row.target_id === variables.targetId ? { ...row, ...updated } : row,
        ),
      );
      void invalidateConnections();
    },
  });

  const disconnect = useMutation({
    mutationFn: (targetId: string) => integrationsAPI.disconnectConnection(integrationId, targetId),
    onSuccess: () => {
      void invalidateConnections();
    },
  });

  const test = useMutation({
    mutationFn: ({
      targetId,
      config,
    }: {
      targetId: string;
      config: IntegrationConnectionTestRequest["config"];
    }) => integrationsAPI.testConnection(integrationId, targetId, config),
  });

  const push = useMutation({
    mutationFn: (input: string | { targetId: string; selection?: IntegrationPushSelection[] }) => {
      if (typeof input === "string") return integrationsAPI.pushConnection(integrationId, input);
      return integrationsAPI.pushConnection(integrationId, input.targetId, input.selection);
    },
    onSuccess: () => {
      void invalidateConnections();
    },
  });

  const preview = useMutation({
    mutationFn: (targetId: string) => integrationsAPI.previewConnection(integrationId, targetId),
  });

  const retry = useMutation({
    mutationFn: (targetId: string) => integrationsAPI.retryConnection(integrationId, targetId),
    onSuccess: () => {
      void invalidateConnections();
    },
  });

  return { save, disconnect, test, push, preview, retry };
}

export function useLidarrPreview(integrationId: string) {
  return useMutation({
    mutationFn: ({
      targetId,
      offset = 0,
      sortBy = "artist",
      sortOrder = "asc",
      q,
      refresh = false,
    }: {
      targetId: string;
      offset?: number;
      sortBy?: "artist" | "tracks" | "playlists";
      sortOrder?: "asc" | "desc";
      q?: string;
      refresh?: boolean;
    }) =>
      integrationsAPI.previewConnection(integrationId, targetId, {
        offset,
        sortBy,
        sortOrder,
        q,
        refresh,
      }),
  });
}

export function useLidarrResolve(integrationId: string) {
  return useMutation({
    mutationFn: ({
      targetId,
      body,
    }: {
      targetId: string;
      body: IntegrationResolveRequest;
    }) => integrationsAPI.resolveConnection(integrationId, targetId, body),
  });
}
