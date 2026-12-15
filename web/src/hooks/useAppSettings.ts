/**
 * Shared app-settings query + update mutation (the settings group seam).
 *
 * One cache key (QUERY_KEYS.settings) serves every settings screen:
 * Sources/Targets poll it on the shared 30s cadence, while the one-shot
 * consumers (useSettingsForm screens, Network) pass poll:false and fetch
 * once per mount. Each consumer keeps its own form/dirty state on top of
 * the query data (see useSources/useTargets/useSettingsForm) - this hook
 * owns only the wire read and the update write.
 *
 * The update mutation invalidates the settings key plus the targets
 * prefix (which covers the configured-targets list key): a settings save
 * is displayed by the Sources/Targets screens and by the schedule form's
 * target select, so all of those must refresh. Mutations throw and the
 * calling hook/page owns the toast, matching the pre-migration contract.
 * There are no optimistic updates: consumers keep their old post-success
 * local patches from the mutateAsync result.
 *
 * This key is deliberately NOT the pre-auth settings probe key used by
 * CheckSetup/UnifiedSetup (see useSetupProbes): those probes suppress the
 * global unauthorized redirect and cache forever, so they live outside
 * the ['settings'] prefix and are not invalidated by a settings save.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { QUERY_KEYS } from "../api/query-keys";
import { type AppSettings, type SettingsUpdate, settingsAPI } from "../api/settings";
import { POLLING_CONFIG } from "../lib/pollingConfig";

export interface UseSettingsQueryOptions {
  /** Poll on the shared 30s cadence (Sources/Targets); default one-shot. */
  poll?: boolean;
}

export function useSettingsQuery({ poll = false }: UseSettingsQueryOptions = {}) {
  return useQuery({
    queryKey: QUERY_KEYS.settings,
    queryFn: ({ signal }) => settingsAPI.getSettings(signal),
    refetchInterval: poll ? POLLING_CONFIG.DEFAULT_INTERVAL : false,
  });
}

export function useUpdateSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: SettingsUpdate): Promise<AppSettings> => settingsAPI.updateSettings(input),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.settings });
      // The configured-targets list (child of the targets prefix) is
      // derived from saved settings and displayed outside settings screens.
      void queryClient.invalidateQueries({ queryKey: QUERY_KEYS.targets });
    },
  });
}
