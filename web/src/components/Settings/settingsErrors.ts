import type { ErrorSummaryItem } from "@ui";

/** Map settings field keys to the DOM ids of their focusable controls. */
export type SettingsFieldIds = Record<string, string>;

/**
 * Convert field-keyed validation messages into ErrorSummary items whose
 * wording matches the inline Field errors and whose links focus the matching
 * control. Unknown keys render as form-level items without a target id.
 */
export function settingsErrorSummaryItems(
  errors: Record<string, string | undefined>,
  fieldIds: SettingsFieldIds,
): ErrorSummaryItem[] {
  const items: ErrorSummaryItem[] = [];
  const seen = new Set<string>();
  for (const [key, message] of Object.entries(errors)) {
    if (!message || seen.has(key)) continue;
    seen.add(key);
    const fieldId = fieldIds[key];
    if (fieldId) {
      items.push({ fieldId, message });
    } else {
      items.push({ message });
    }
  }
  return items;
}
