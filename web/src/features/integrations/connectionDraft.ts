/**
 * Pure draft/validation helpers for the metadata-driven connection card.
 *
 * Every form control, its initial value and its persisted payload are derived
 * from `IntegrationConfigField` metadata and `connection.config` (the generic
 * secret-free persisted config mapping). The conventions beyond metadata are
 * wire conventions shared by the integration API: a secret field named `x`
 * reports configured state in `connection.secrets_set[x]`,
 * `confirm_on_change` marks fields that require confirmation before changing,
 * and `options_source: "draft_test_statuses"` marks a field populated by a
 * draft connection test. No integration field list or key suffix is hard-coded
 * here.
 */

import type {
  IntegrationConfigField,
  IntegrationConnection,
  IntegrationStatusOption,
  IntegrationTestOption,
  IntegrationTestResponse,
} from "../../api/integrations";

export type DraftValue = string | boolean;
export type ConnectionDraft = Record<string, DraftValue>;

export interface SecretDraftState {
  value: string;
  clear: boolean;
}

export interface BuildConfigResult {
  config: Record<string, unknown>;
  errors: Record<string, string>;
}

export function connectionRecord(connection: IntegrationConnection): Record<string, unknown> {
  return connection as unknown as Record<string, unknown>;
}

export function isSecretConfigured(
  connection: IntegrationConnection,
  field: IntegrationConfigField,
): boolean {
  const flags = connection.secrets_set;
  if (!flags || typeof flags !== "object") return false;
  return Object.hasOwn(flags, field.key) && Boolean(flags[field.key]);
}

export function fieldUsesDraftTestStatuses(field: IntegrationConfigField): boolean {
  return field.options_source === "draft_test_statuses";
}

const DRAFT_TEST_SELECT_SOURCES: ReadonlySet<string> = new Set([
  "draft_test_root_folders",
  "draft_test_quality_profiles",
  "draft_test_metadata_profiles",
]);

export function fieldUsesDraftTestSelectOptions(field: IntegrationConfigField): boolean {
  return field.options_source != null && DRAFT_TEST_SELECT_SOURCES.has(field.options_source);
}

export function fieldUsesDraftTestOptions(field: IntegrationConfigField): boolean {
  return fieldUsesDraftTestStatuses(field) || fieldUsesDraftTestSelectOptions(field);
}

export function draftSelectOptionsFromTest(
  field: IntegrationConfigField,
  testResult: IntegrationTestResponse | null,
): IntegrationTestOption[] {
  if (!testResult?.ok) return [];
  switch (field.options_source) {
    case "draft_test_root_folders":
      return testResult.root_folders ?? [];
    case "draft_test_quality_profiles":
      return testResult.quality_profiles ?? [];
    case "draft_test_metadata_profiles":
      return testResult.metadata_profiles ?? [];
    default:
      return [];
  }
}

export function connectionConfigValue(connection: IntegrationConnection, key: string): unknown {
  const config = connection.config;
  if (config && typeof config === "object" && Object.hasOwn(config, key)) {
    return config[key];
  }
  // Compatibility fallback for responses/fixtures that only carry the legacy
  // typed projection of a non-secret field. `config` always wins when present.
  const record = connectionRecord(connection);
  return Object.hasOwn(record, key) ? record[key] : undefined;
}

export function buildDraft(
  connection: IntegrationConnection,
  fields: IntegrationConfigField[],
): ConnectionDraft {
  const draft: ConnectionDraft = {};
  for (const field of fields) {
    if (field.secret) {
      draft[field.key] = "";
      continue;
    }
    const raw = connectionConfigValue(connection, field.key);
    if (field.type === "boolean") {
      draft[field.key] = Boolean(raw);
    } else {
      draft[field.key] = raw === null || raw === undefined ? "" : String(raw);
    }
  }
  return draft;
}

export function emptySecretDrafts(
  fields: IntegrationConfigField[],
): Record<string, SecretDraftState> {
  const drafts: Record<string, SecretDraftState> = {};
  for (const field of fields) {
    if (field.secret) drafts[field.key] = { value: "", clear: false };
  }
  return drafts;
}

interface BuildConfigOptions {
  /** Draft tests skip required errors for fields populated by the test itself. */
  skipDraftTestOptionRequired?: boolean;
  testResult?: IntegrationTestResponse | null;
}

function buildFieldValue(
  field: IntegrationConfigField,
  raw: DraftValue | undefined,
  options: BuildConfigOptions = {},
): { value?: unknown; error?: string } {
  if (field.type === "boolean") {
    return { value: Boolean(raw) };
  }

  const text = typeof raw === "string" ? raw : "";
  const trimmed = text.trim();
  if (trimmed === "") {
    if (field.required) {
      if (options.skipDraftTestOptionRequired && fieldUsesDraftTestSelectOptions(field)) {
        return {};
      }
      return { error: `${field.label} is required` };
    }
    return { value: null };
  }

  if (field.type === "integer" || field.type === "number") {
    const numeric = Number(trimmed);
    if (!Number.isFinite(numeric) || (field.type === "integer" && !Number.isInteger(numeric))) {
      return { error: "Enter a whole number" };
    }
    if (typeof field.min === "number" && numeric < field.min) {
      return { error: `Must be at least ${field.min}` };
    }
    if (typeof field.max === "number" && numeric > field.max) {
      return { error: `Must be at most ${field.max}` };
    }
    return { value: numeric };
  }

  if (fieldUsesDraftTestSelectOptions(field)) {
    if (options.testResult?.ok) {
      const available = draftSelectOptionsFromTest(field, options.testResult);
      if (!available.some((option) => option.value === trimmed)) {
        return {
          error:
            "The saved value was not found on the server. Run Test connection and choose an available option.",
        };
      }
    }
    return { value: trimmed };
  }

  if (field.type === "select") {
    if (field.options && field.options.length > 0 && !field.options.includes(trimmed)) {
      return { error: "Select one of the available options" };
    }
    return { value: trimmed };
  }

  return { value: trimmed };
}

/**
 * Build the PUT/test config document from the current draft.
 * - non-secret fields are coerced per metadata type and validated against
 *   required/min/max constraints;
 * - secret fields are write-only: blank/omitted keeps, non-empty replaces,
 *   and the explicit clear action sends JSON null.
 */
export function buildConnectionConfig(
  fields: IntegrationConfigField[],
  draft: ConnectionDraft,
  secretDrafts: Record<string, SecretDraftState>,
  options: BuildConfigOptions = {},
): BuildConfigResult {
  const config: Record<string, unknown> = {};
  const errors: Record<string, string> = {};

  for (const field of fields) {
    if (field.secret) {
      const secret = secretDrafts[field.key] ?? { value: "", clear: false };
      if (secret.clear) {
        config[field.key] = null;
      } else if (secret.value.trim() !== "") {
        config[field.key] = secret.value;
      }
      continue;
    }
    const result = buildFieldValue(field, draft[field.key], options);
    if (result.error) {
      errors[field.key] = result.error;
    } else if (result.value !== undefined) {
      config[field.key] = result.value;
    }
  }

  return { config, errors };
}

export function isConnectionDirty(
  fields: IntegrationConfigField[],
  draft: ConnectionDraft,
  baseline: ConnectionDraft,
  secretDrafts: Record<string, SecretDraftState>,
  connection: IntegrationConnection,
  enabled: boolean,
  baselineEnabled: boolean,
  autoPush: boolean,
  baselineAutoPush: boolean,
): boolean {
  if (enabled !== baselineEnabled || autoPush !== baselineAutoPush) return true;
  for (const field of fields) {
    if (field.secret) {
      const secret = secretDrafts[field.key];
      if (!secret) continue;
      if (secret.value.trim() !== "") return true;
      if (secret.clear && isSecretConfigured(connection, field)) return true;
    } else if (draft[field.key] !== baseline[field.key]) {
      return true;
    }
  }
  return false;
}

export function isConnectionOperable(
  connection: IntegrationConnection,
  fields: IntegrationConfigField[],
): boolean {
  if (!connection.configured || !connection.enabled) return false;
  for (const field of fields) {
    if (field.secret) {
      // Talking to the peer requires every declared credential; integrations
      // often mark a credential optional in metadata (Dispatch's token) while
      // operations still need the stored value.
      if (!isSecretConfigured(connection, field)) return false;
      continue;
    }
    if (!field.required) continue;
    const value = connectionConfigValue(connection, field.key);
    if (value === null || value === undefined || String(value).trim() === "") return false;
  }
  return true;
}

export function statusOptionsFromTest(
  testResult: IntegrationTestResponse | null,
): IntegrationStatusOption[] {
  if (!testResult?.ok) return [];
  const options = [...(testResult.statuses ?? [])];
  const current = testResult.resolve_status;
  if (current && !options.some((option) => option.id === current.id)) {
    options.push(current);
  }
  return options;
}
