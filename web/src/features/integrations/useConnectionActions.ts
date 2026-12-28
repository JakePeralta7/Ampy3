/**
 * API side effects for the metadata-driven connection card: draft test,
 * save (including the change-confirmation flow), manual push/retry,
 * disconnect and reload. Form state lives in useConnectionDraft.
 */

import { useState } from "react";
import { ApiError, fieldErrorsOf } from "../../api/client";
import type { IntegrationConnection } from "../../api/integrations";
import { useIntegrationConnectionMutations } from "../../hooks/useIntegrations";
import { getErrorMessage } from "../../lib/utils";
import type { ConnectionDraftState } from "./useConnectionDraft";

export const REVISION_CONFLICT_MESSAGE =
  "This connection changed since it was loaded. Reload to get the latest revision, then review your changes and try again.";

function isConflictCode(err: unknown, code: string): boolean {
  return err instanceof ApiError && err.status === 409 && err.message.includes(code);
}

export interface ConnectionActionMessages {
  confirmAbandonSaved: string;
  disconnected: string;
}

const DEFAULT_ACTION_MESSAGES: ConnectionActionMessages = {
  confirmAbandonSaved: "Connection saved.",
  disconnected: "Connection disconnected. Stored credentials were cleared.",
};

interface UseConnectionActionsArgs {
  integrationId: string;
  connection: IntegrationConnection;
  draft: ConnectionDraftState;
  onReload?: () => Promise<unknown>;
  messages?: Partial<ConnectionActionMessages>;
  lockAutoPushOff?: boolean;
}

export function useConnectionActions({
  integrationId,
  connection,
  draft,
  onReload,
  messages: messageOverrides,
  lockAutoPushOff = false,
}: UseConnectionActionsArgs) {
  const messages: ConnectionActionMessages = {
    ...DEFAULT_ACTION_MESSAGES,
    ...messageOverrides,
  };
  const mutations = useIntegrationConnectionMutations(integrationId);

  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [pushing, setPushing] = useState(false);
  const [retrying, setRetrying] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [confirmProjectOpen, setConfirmProjectOpen] = useState(false);
  const [confirmDisconnectOpen, setConfirmDisconnectOpen] = useState(false);

  const {
    enabled,
    autoPush,
    confirmChangeRequired,
    setError,
    setSuccessMessage,
    setConflict,
    setFieldErrors,
    setTestResult,
    invalidateDraftTestResult,
    validateAndBuild,
    resetDraft,
    applySavedConnection,
  } = draft;

  const handleTest = async () => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    invalidateDraftTestResult();
    const config = validateAndBuild({ skipDraftTestOptionRequired: true });
    if (!config) return;
    setTesting(true);
    try {
      const result = await mutations.test.mutateAsync({
        targetId: connection.target_id,
        config,
      });
      setTestResult(result);
    } catch (err) {
      if (err instanceof ApiError) {
        const fieldErrors = fieldErrorsOf(err);
        if (Object.keys(fieldErrors).length > 0) setFieldErrors(fieldErrors);
      }
      setError(getErrorMessage(err, "Failed to test connection"));
    } finally {
      setTesting(false);
    }
  };

  const performSave = async (confirmAbandon: boolean) => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    const config = validateAndBuild();
    if (!config) return;
    setSaving(true);
    try {
      const updated = await mutations.save.mutateAsync({
        targetId: connection.target_id,
        body: {
          enabled,
          auto_push: lockAutoPushOff ? false : autoPush,
          expected_revision: connection.revision,
          confirm_abandon: confirmAbandon,
          config,
        },
      });
      applySavedConnection(updated);
      setSuccessMessage(confirmAbandon ? messages.confirmAbandonSaved : "Connection saved.");
    } catch (err) {
      if (isConflictCode(err, "project_change_requires_confirmation")) {
        setConfirmProjectOpen(true);
        return;
      }
      if (isConflictCode(err, "settings_revision_conflict")) {
        setConflict(true);
        setError(REVISION_CONFLICT_MESSAGE);
        return;
      }
      if (err instanceof ApiError) {
        const fieldErrors = fieldErrorsOf(err);
        if (Object.keys(fieldErrors).length > 0) setFieldErrors(fieldErrors);
      }
      setError(getErrorMessage(err, "Failed to save connection"));
    } finally {
      setSaving(false);
    }
  };

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    if (!validateAndBuild()) return;
    if (confirmChangeRequired) {
      setConfirmProjectOpen(true);
      return;
    }
    await performSave(false);
  };

  const handleConfirmProjectChange = async () => {
    setConfirmProjectOpen(false);
    await performSave(true);
  };

  const handleReload = async () => {
    resetDraft();
    await onReload?.();
  };

  const handlePush = async () => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    setPushing(true);
    try {
      const result = await mutations.push.mutateAsync(connection.target_id);
      setSuccessMessage(`Manual push queued (delivery #${result.delivery_id}).`);
    } catch (err) {
      setError(getErrorMessage(err, "Failed to queue manual push"));
    } finally {
      setPushing(false);
    }
  };

  const handleRetry = async () => {
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    setRetrying(true);
    try {
      const result = await mutations.retry.mutateAsync(connection.target_id);
      setSuccessMessage(
        result.reset > 0
          ? `Retried ${result.reset} failed deliver${result.reset === 1 ? "y" : "ies"}.`
          : "No failed deliveries to retry.",
      );
    } catch (err) {
      setError(getErrorMessage(err, "Failed to retry deliveries"));
    } finally {
      setRetrying(false);
    }
  };

  const handleDisconnect = async () => {
    setConfirmDisconnectOpen(false);
    setSuccessMessage(null);
    setConflict(false);
    setError(null);
    setDisconnecting(true);
    try {
      await mutations.disconnect.mutateAsync(connection.target_id);
      setTestResult(null);
      setSuccessMessage(messages.disconnected);
    } catch (err) {
      setError(getErrorMessage(err, "Failed to disconnect connection"));
    } finally {
      setDisconnecting(false);
    }
  };

  return {
    saving,
    testing,
    pushing,
    retrying,
    disconnecting,
    confirmProjectOpen,
    setConfirmProjectOpen,
    confirmDisconnectOpen,
    setConfirmDisconnectOpen,
    handleTest,
    handleSubmit,
    handleConfirmProjectChange,
    handleReload,
    handlePush,
    handleRetry,
    handleDisconnect,
  };
}
