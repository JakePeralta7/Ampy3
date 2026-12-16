import { Button } from "@ui";

interface SettingsFormActionsProps {
  loading?: boolean;
  saveLabel?: string;
  /** True when the form differs from its loaded/saved baseline. */
  dirty: boolean;
  onReset: () => void;
}

/**
 * Host-owned form actions for the settings screens: explicit Save plus a
 * Reset/discard button that restores the loaded baseline and stays disabled
 * when the form is clean. Uses the same layout as the shared FormActions.
 */
export function SettingsFormActions({
  loading = false,
  saveLabel = "Save Changes",
  dirty,
  onReset,
}: SettingsFormActionsProps) {
  return (
    <div className="flex flex-wrap items-center justify-end gap-3 pt-2">
      <Button
        type="button"
        variant="secondary"
        onClick={onReset}
        disabled={!dirty || loading}
        title="Discard unsaved changes"
      >
        Reset
      </Button>
      <Button type="submit" loading={loading}>
        {loading ? "Saving…" : saveLabel}
      </Button>
    </div>
  );
}
