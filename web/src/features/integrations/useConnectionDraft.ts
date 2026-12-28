/**
 * Form state for the metadata-driven connection card: the editable draft,
 * its saved baseline, write-only secret drafts, the connection-level toggles
 * and the draft connection-test result. State only - API side effects live in
 * useConnectionActions.
 */

import { useEffect, useState } from "react";
import type {
  IntegrationConfigField,
  IntegrationConnection,
  IntegrationTestResponse,
} from "../../api/integrations";
import {
  buildConnectionConfig,
  buildDraft,
  type ConnectionDraft,
  draftSelectOptionsFromTest,
  emptySecretDrafts,
  fieldUsesDraftTestOptions,
  fieldUsesDraftTestSelectOptions,
  isConnectionDirty,
  type SecretDraftState,
  statusOptionsFromTest,
} from "./connectionDraft";

interface UseConnectionDraftArgs {
  connection: IntegrationConnection;
  fields: IntegrationConfigField[];
}

export function useConnectionDraft({ connection, fields }: UseConnectionDraftArgs) {
  const [draft, setDraft] = useState<ConnectionDraft>(() => buildDraft(connection, fields));
  const [baseline, setBaseline] = useState<ConnectionDraft>(() => buildDraft(connection, fields));
  const [secretDrafts, setSecretDrafts] = useState<Record<string, SecretDraftState>>(() =>
    emptySecretDrafts(fields),
  );
  const [enabled, setEnabled] = useState(connection.enabled);
  const [baselineEnabled, setBaselineEnabled] = useState(connection.enabled);
  const [autoPush, setAutoPush] = useState(connection.auto_push);
  const [baselineAutoPush, setBaselineAutoPush] = useState(connection.auto_push);

  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [testResult, setTestResultState] = useState<IntegrationTestResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [conflict, setConflict] = useState(false);

  // Reseed from each confirmed server revision (save, reload, disconnect).
  // Connection-only invalidations such as push keep the same revision and do
  // not discard unsaved edits.
  // biome-ignore lint/correctness/useExhaustiveDependencies: fields are metadata for the connection revision
  useEffect(() => {
    const next = buildDraft(connection, fields);
    setDraft(next);
    setBaseline(next);
    setSecretDrafts(emptySecretDrafts(fields));
    setEnabled(connection.enabled);
    setBaselineEnabled(connection.enabled);
    setAutoPush(connection.auto_push);
    setBaselineAutoPush(connection.auto_push);
    setTestResultState(null);
    setFieldErrors({});
    setConflict(false);
    setError(null);
  }, [
    connection.revision,
    connection.configured,
    connection.target_id,
    connection.integration_id,
    fields,
  ]);

  const setTestResult = (result: IntegrationTestResponse | null) => {
    setTestResultState(result);
    if (result?.ok) {
      setDraft((prev) => {
        const next = { ...prev };
        let changed = false;
        for (const field of fields) {
          if (field.secret || !fieldUsesDraftTestSelectOptions(field)) continue;
          const rawValue = prev[field.key];
          const existing = typeof rawValue === "string" ? rawValue.trim() : "";
          const options = draftSelectOptionsFromTest(field, result);
          if (existing === "" && options.length === 1) {
            next[field.key] = options[0].value;
            changed = true;
          }
        }
        return changed ? next : prev;
      });
      setFieldErrors((prev) => {
        const next = { ...prev };
        let changed = false;
        for (const field of fields) {
          if (fieldUsesDraftTestSelectOptions(field) && field.key in next) {
            delete next[field.key];
            changed = true;
          }
        }
        return changed ? next : prev;
      });
    }
  };

  const statusOptions = statusOptionsFromTest(testResult);
  const dirty = isConnectionDirty(
    fields,
    draft,
    baseline,
    secretDrafts,
    connection,
    enabled,
    baselineEnabled,
    autoPush,
    baselineAutoPush,
  );

  const confirmOnChangeFields = fields.filter((field) => field.confirm_on_change && !field.secret);
  const confirmChangeRequired =
    connection.configured &&
    confirmOnChangeFields.some((field) => {
      const baselineValue = baseline[field.key];
      const draftValue = draft[field.key];
      if (draftValue === baselineValue) return false;
      if (field.type === "boolean") {
        return baselineValue !== undefined && draftValue !== baselineValue;
      }
      return typeof baselineValue === "string" && baselineValue !== "";
    });

  const invalidateDraftTestResult = () => {
    setTestResultState(null);
  };

  const setDraftField = (key: string, value: string | boolean) => {
    const field = fields.find((candidate) => candidate.key === key);
    // Selecting a value sourced from the draft test (e.g. a resolve status)
    // does not change the connection-defining inputs, so keep the test result
    // and its options. Every other edit invalidates the tested project/status
    // metadata.
    if (!field || !fieldUsesDraftTestOptions(field)) {
      invalidateDraftTestResult();
    }
    setDraft((prev) => ({ ...prev, [key]: value }));
    setFieldErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    if (!conflict) setError(null);
  };

  const setSecretField = (key: string, value: string) => {
    invalidateDraftTestResult();
    setSecretDrafts((prev) => ({
      ...prev,
      [key]: { value, clear: false },
    }));
    setFieldErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
    if (!conflict) setError(null);
  };

  const setSecretClear = (key: string, clear: boolean) => {
    invalidateDraftTestResult();
    setSecretDrafts((prev) => ({
      ...prev,
      [key]: { value: clear ? "" : (prev[key]?.value ?? ""), clear },
    }));
    if (!conflict) setError(null);
  };

  const resetDraft = () => {
    setDraft({ ...baseline });
    setSecretDrafts(emptySecretDrafts(fields));
    setEnabled(baselineEnabled);
    setAutoPush(baselineAutoPush);
    setFieldErrors({});
    setConflict(false);
    setError(null);
    setSuccessMessage(null);
    invalidateDraftTestResult();
  };

  const validateAndBuild = (options?: { skipDraftTestOptionRequired?: boolean }) => {
    const built = buildConnectionConfig(fields, draft, secretDrafts, {
      ...options,
      testResult,
    });
    setFieldErrors(built.errors);
    if (Object.keys(built.errors).length > 0) {
      setError("Fix the highlighted fields before continuing.");
      return null;
    }
    return built.config;
  };

  /** Reseed the editable state from a saved server connection. */
  const applySavedConnection = (updated: IntegrationConnection) => {
    const next = buildDraft(updated, fields);
    setDraft(next);
    setBaseline(next);
    setSecretDrafts(emptySecretDrafts(fields));
    setEnabled(updated.enabled);
    setBaselineEnabled(updated.enabled);
    setAutoPush(updated.auto_push);
    setBaselineAutoPush(updated.auto_push);
    setTestResultState(null);
    setFieldErrors({});
  };

  return {
    draft,
    secretDrafts,
    enabled,
    setEnabled,
    autoPush,
    setAutoPush,
    fieldErrors,
    setFieldErrors,
    testResult,
    setTestResult,
    statusOptions,
    dirty,
    confirmChangeRequired,
    error,
    setError,
    successMessage,
    setSuccessMessage,
    conflict,
    setConflict,
    invalidateDraftTestResult,
    setDraftField,
    setSecretField,
    setSecretClear,
    resetDraft,
    validateAndBuild,
    applySavedConnection,
  };
}

export type ConnectionDraftState = ReturnType<typeof useConnectionDraft>;
