import { Button } from "@ui";
import { AlignLeft, ChevronLeft, ChevronRight, Copy, LayoutGrid } from "lucide-react";

interface CanvasToolbarProps {
  ruleName: string;
  isDefault: boolean;
  saving?: boolean;
  onBack: () => void;
  onNameChange: (name: string) => void;
  onTidyUp: () => void;
  onTogglePalette: () => void;
  onToggleInspector: () => void;
  onClone: () => void;
  onSave: () => void;
}

/** Rule canvas header: back, rule name, tidy-up, panel toggles and save/clone. */
export function CanvasToolbar({
  ruleName,
  isDefault,
  saving,
  onBack,
  onNameChange,
  onTidyUp,
  onTogglePalette,
  onToggleInspector,
  onClone,
  onSave,
}: CanvasToolbarProps) {
  return (
    <>
      <div className="flex items-center gap-3 px-4 py-2 border-b border-border bg-bg-surface">
        {/* Plain navigate: the page's useBlocker intercepts it while dirty. */}
        <Button variant="ghost" size="xs" onClick={onBack}>
          ← Back
        </Button>
        <input
          type="text"
          value={ruleName}
          onChange={(e) => onNameChange(e.target.value)}
          readOnly={isDefault}
          className="flex-1 px-2 py-1 text-sm font-medium bg-transparent border border-border rounded-sm focus-ring text-fg disabled:opacity-50"
          placeholder="Rule name"
        />
        {/* Tidy Up — applies auto-layout */}
        <Button
          variant="secondary"
          size="xs"
          icon={<LayoutGrid size={12} />}
          onClick={onTidyUp}
          title="Automatically tidy up node positions"
        >
          Tidy Up
        </Button>
        {/* Toggle panels */}
        <Button
          variant="ghost"
          size="xs"
          icon={<ChevronLeft size={14} />}
          onClick={onTogglePalette}
          title="Toggle node palette (Ctrl+Alt+L)"
        />
        <Button
          variant="ghost"
          size="xs"
          icon={<ChevronRight size={14} />}
          onClick={onToggleInspector}
          title="Toggle inspector (Ctrl+Alt+R)"
        />
        {isDefault ? (
          <Button variant="secondary" size="sm" icon={<Copy size={14} />} onClick={onClone}>
            Clone to Edit
          </Button>
        ) : (
          <Button variant="primary" size="sm" onClick={onSave} disabled={saving} loading={saving}>
            {saving ? "Saving..." : "Save"}
          </Button>
        )}
      </div>

      {isDefault && (
        <div className="flex items-center gap-2 px-4 py-2 bg-accent-500/10 border-b border-accent-500/20 text-xs text-accent-500">
          <AlignLeft size={12} />
          This is a built-in default rule and cannot be edited.
        </div>
      )}
    </>
  );
}
