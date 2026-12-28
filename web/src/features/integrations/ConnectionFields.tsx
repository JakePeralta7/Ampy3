/**
 * Presentational metadata-driven config fields for the connection card.
 * Values, validation errors and handlers come from useConnectionDraft; these
 * components only render them.
 */

import { Badge, CheckboxField, Field, Input, Select } from "@ui";
import type {
  IntegrationConfigField,
  IntegrationConnection,
  IntegrationStatusOption,
  IntegrationTestResponse,
} from "../../api/integrations";
import type { ConnectionDraft, SecretDraftState } from "./connectionDraft";
import {
  draftSelectOptionsFromTest,
  fieldUsesDraftTestSelectOptions,
  fieldUsesDraftTestStatuses,
  isSecretConfigured,
} from "./connectionDraft";

interface FieldSharedProps {
  connection: IntegrationConnection;
  draft: ConnectionDraft;
  secretDrafts: Record<string, SecretDraftState>;
  fieldErrors: Record<string, string>;
  statusOptions: IntegrationStatusOption[];
  testResult: IntegrationTestResponse | null;
  integrationName: string;
  saving: boolean;
  fieldDomId: (key: string) => string;
  onDraftFieldChange: (key: string, value: string | boolean) => void;
  onSecretFieldChange: (key: string, value: string) => void;
  onSecretClearChange: (key: string, clear: boolean) => void;
}

interface ConnectionFieldProps extends FieldSharedProps {
  field: IntegrationConfigField;
}

export function SecretConnectionField({
  field,
  connection,
  secretDrafts,
  fieldErrors,
  saving,
  fieldDomId,
  onSecretFieldChange,
  onSecretClearChange,
}: ConnectionFieldProps) {
  const id = fieldDomId(field.key);
  const configured = isSecretConfigured(connection, field);
  const secret = secretDrafts[field.key] ?? { value: "", clear: false };
  const willClear = secret.clear && configured;
  const willReplace = secret.value.trim() !== "" && !secret.clear;
  return (
    <div className="space-y-2">
      <Field id={id} label={field.label} hint={field.hint} error={fieldErrors[field.key]}>
        <Input
          id={id}
          type="password"
          autoComplete="new-password"
          value={secret.value}
          onChange={(event) => onSecretFieldChange(field.key, event.target.value)}
          placeholder={
            configured
              ? "Leave blank to keep the stored value"
              : (field.placeholder ?? `Enter ${field.label.toLowerCase()}`)
          }
          spellCheck={false}
          disabled={saving}
        />
      </Field>
      <div className="flex flex-wrap items-center gap-2 text-xs text-fg-muted">
        <Badge variant={configured ? "success" : "neutral"}>
          {configured ? "Configured" : "Not configured"}
        </Badge>
        {willClear ? (
          <span role="status">Stored value will be cleared on save.</span>
        ) : willReplace ? (
          <span role="status">Saving will replace the stored value.</span>
        ) : configured ? (
          <span>Stored encrypted; the value is never displayed.</span>
        ) : (
          <span>No value stored.</span>
        )}
      </div>
      {configured && (
        <fieldset disabled={saving}>
          <CheckboxField
            id={`${id}-clear`}
            label={`Clear stored ${field.label} on save`}
            checked={secret.clear}
            onChange={(checked) => onSecretClearChange(field.key, checked)}
          />
        </fieldset>
      )}
    </div>
  );
}

export function ConnectionField({
  field,
  draft,
  fieldErrors,
  statusOptions,
  testResult,
  integrationName,
  saving,
  fieldDomId,
  onDraftFieldChange,
}: ConnectionFieldProps) {
  const id = fieldDomId(field.key);
  const value = draft[field.key];
  const error = fieldErrors[field.key];

  if (field.type === "boolean") {
    return (
      <fieldset disabled={saving} className="space-y-1">
        <CheckboxField
          id={id}
          label={field.label}
          checked={Boolean(value)}
          onChange={(checked) => onDraftFieldChange(field.key, checked)}
          hint={field.hint ?? undefined}
        />
        {error && (
          <p id={`${id}-error`} role="alert" className="text-xs text-danger-700">
            {error}
          </p>
        )}
      </fieldset>
    );
  }

  if (fieldUsesDraftTestStatuses(field)) {
    const stringValue = typeof value === "string" ? value : "";
    const hasCurrent = statusOptions.some((option) => String(option.id) === stringValue);
    const statusHint = [
      field.hint,
      statusOptions.length > 0
        ? "Statuses loaded from the draft test."
        : "Run Test connection to load statuses for the selected project.",
    ]
      .filter(Boolean)
      .join(" ");
    return (
      <Field id={id} label={field.label} hint={statusHint} error={error}>
        <Select
          id={id}
          value={stringValue}
          onChange={(event) => onDraftFieldChange(field.key, event.target.value)}
          disabled={saving}
        >
          <option value="">Not set (use peer default)</option>
          {statusOptions.map((option) => (
            <option key={option.id} value={String(option.id)}>
              {option.name} ({option.category})
            </option>
          ))}
          {stringValue !== "" && !hasCurrent && (
            <option value={stringValue}>Status #{stringValue}</option>
          )}
        </Select>
      </Field>
    );
  }

  if (fieldUsesDraftTestSelectOptions(field)) {
    const stringValue = typeof value === "string" ? value : "";
    const options = draftSelectOptionsFromTest(field, testResult);
    const hasCurrent = options.some((option) => option.value === stringValue);
    const freshTest = Boolean(testResult?.ok);
    const selectHint = [
      field.hint,
      options.length > 0
        ? "Options loaded from the draft test."
        : "Run Test connection to load options.",
    ]
      .filter(Boolean)
      .join(" ");
    return (
      <Field id={id} label={field.label} hint={selectHint} error={error}>
        <Select
          id={id}
          value={stringValue}
          onChange={(event) => onDraftFieldChange(field.key, event.target.value)}
          disabled={saving}
        >
          <option value="">Select a {field.label.toLowerCase()}</option>
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.detail ? `${option.label} — ${option.detail}` : option.label}
            </option>
          ))}
          {stringValue !== "" && !hasCurrent && (
            <option value={stringValue}>
              {freshTest
                ? `Current saved value (not found in ${integrationName})`
                : `Current saved value: ${stringValue}`}
            </option>
          )}
        </Select>
      </Field>
    );
  }

  if (field.type === "select") {
    const stringValue = typeof value === "string" ? value : "";
    const options = field.options ?? [];
    return (
      <Field id={id} label={field.label} hint={field.hint} error={error}>
        <Select
          id={id}
          value={stringValue}
          onChange={(event) => onDraftFieldChange(field.key, event.target.value)}
          disabled={saving}
        >
          {options.map((option) => (
            <option key={option} value={option}>
              {field.option_labels?.[option] ?? option}
            </option>
          ))}
          {stringValue !== "" && !options.includes(stringValue) && (
            <option value={stringValue}>{stringValue}</option>
          )}
        </Select>
      </Field>
    );
  }

  if (field.type === "integer" || field.type === "number") {
    return (
      <Field id={id} label={field.label} hint={field.hint} error={error}>
        <Input
          id={id}
          type="number"
          min={field.min ?? undefined}
          max={field.max ?? undefined}
          value={typeof value === "string" ? value : ""}
          onChange={(event) => onDraftFieldChange(field.key, event.target.value)}
          placeholder={field.placeholder ?? undefined}
          disabled={saving}
        />
      </Field>
    );
  }

  const inputType = field.type === "url" ? "url" : field.type === "password" ? "password" : "text";
  return (
    <Field id={id} label={field.label} hint={field.hint} error={error}>
      <Input
        id={id}
        type={inputType}
        value={typeof value === "string" ? value : ""}
        onChange={(event) => onDraftFieldChange(field.key, event.target.value)}
        placeholder={field.placeholder ?? undefined}
        disabled={saving}
      />
    </Field>
  );
}

export function ConnectionFields(props: FieldSharedProps & { fields: IntegrationConfigField[] }) {
  const { fields, ...shared } = props;
  return (
    <>
      {fields.map((field) =>
        field.secret ? (
          <SecretConnectionField key={field.key} field={field} {...shared} />
        ) : (
          <ConnectionField key={field.key} field={field} {...shared} />
        ),
      )}
    </>
  );
}
