import { MultiSelect } from "@ui";
import { useConfiguredTargets } from "../../hooks/useTargets";
import { TARGET_LABELS } from "../../lib/constants";

interface TargetSelectDropdownProps {
  value: string[];
  onChange: (values: string[]) => void;
  disabled?: boolean;
}

export function TargetSelectDropdown({
  value,
  onChange,
  disabled = false,
}: TargetSelectDropdownProps) {
  const { targets: availableTargets, loading } = useConfiguredTargets();

  if (loading) {
    return (
      <div className="w-full rounded-lg border border-border bg-bg-surface px-3 py-2 text-sm text-fg-muted">
        Loading targets...
      </div>
    );
  }

  if (availableTargets.length === 0) {
    return (
      <div className="text-sm text-danger-500">
        No targets configured. Please set up at least one in Settings.
      </div>
    );
  }

  return (
    <MultiSelect
      multiple
      value={value}
      onChange={onChange}
      disabled={disabled}
      options={availableTargets.map((target) => ({
        value: target,
        label: TARGET_LABELS[target] || target,
      }))}
      placeholder="Select targets..."
      emptyMessage="No targets available"
    />
  );
}
