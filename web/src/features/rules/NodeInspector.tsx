import { Button, CheckboxField, Field, Input, Select } from "@ui";
import { type ConfigFieldDef, getNodeDef, getVisibleConfigFields } from "./nodeTypes";

interface NodeInspectorProps {
  nodeId: string | null;
  nodeType: string | null;
  nodeName: string;
  config: Record<string, unknown>;
  onNameChange: (name: string) => void;
  onConfigChange: (config: Record<string, unknown>) => void;
  onDelete: () => void;
  onBreakpointToggle: () => void;
  hasBreakpoint: boolean;
  readOnly?: boolean;
}

export function NodeInspector({
  nodeId,
  nodeType,
  nodeName,
  config,
  onNameChange,
  onConfigChange,
  onDelete,
  onBreakpointToggle,
  hasBreakpoint,
  readOnly = false,
}: NodeInspectorProps) {
  const def = nodeType ? getNodeDef(nodeType) : undefined;

  if (!nodeId || !def) {
    return (
      <div className="w-72 bg-bg-muted border-l border-border p-4 flex-shrink-0">
        <p className="text-xs text-fg-subtle text-center mt-10">Select a node to inspect</p>
      </div>
    );
  }

  const handleFieldChange = (field: ConfigFieldDef, value: unknown) => {
    if (readOnly) return;
    onConfigChange({ ...config, [field.key]: value });
  };

  return (
    <div className="w-72 bg-bg-muted border-l border-border overflow-y-auto flex-shrink-0">
      <div className="p-4 space-y-4">
        {/* Header */}
        <Field label={def.label}>
          <Input
            type="text"
            value={nodeName}
            onChange={(e) => onNameChange(e.target.value)}
            placeholder="Node name"
            disabled={readOnly}
          />
        </Field>

        {/* Config fields */}
        {(() => {
          const visibleFields = getVisibleConfigFields(def, config);
          return (
            visibleFields.length > 0 && (
              <div>
                <div className="mb-2 text-caption font-semibold uppercase tracking-wider text-fg-subtle">
                  Configuration
                </div>
                <div className="space-y-3">
                  {visibleFields.map((field) => (
                    <div key={field.key}>
                      {field.type === "boolean" && (
                        <CheckboxField
                          id={`${nodeId}-${field.key}`}
                          label={field.label}
                          checked={(config[field.key] as boolean) ?? (field.default as boolean)}
                          onChange={(checked) => handleFieldChange(field, checked)}
                        />
                      )}
                      {field.type === "text" && (
                        <Field id={`${nodeId}-${field.key}`} label={field.label}>
                          <Input
                            type="text"
                            value={(config[field.key] as string) ?? (field.default as string)}
                            onChange={(e) => handleFieldChange(field, e.target.value)}
                            disabled={readOnly}
                          />
                        </Field>
                      )}
                      {field.type === "number" && (
                        <Field id={`${nodeId}-${field.key}`} label={field.label}>
                          <Input
                            type="number"
                            value={(config[field.key] as number) ?? (field.default as number)}
                            onChange={(e) =>
                              handleFieldChange(field, parseFloat(e.target.value) || 0)
                            }
                            disabled={readOnly}
                          />
                        </Field>
                      )}
                      {field.type === "slider" && (
                        <Field id={`${nodeId}-${field.key}`} label={field.label}>
                          <div className="flex items-center gap-2">
                            <input
                              id={`${nodeId}-${field.key}`}
                              type="range"
                              min={field.min ?? 0}
                              max={field.max ?? 1}
                              step={field.step ?? 0.05}
                              value={(config[field.key] as number) ?? (field.default as number)}
                              onChange={(e) => handleFieldChange(field, parseFloat(e.target.value))}
                              className="flex-1 accent-accent-500"
                              disabled={readOnly}
                            />
                            <span className="w-10 text-right font-mono text-xs text-fg-muted">
                              {((config[field.key] as number) ?? (field.default as number)).toFixed(
                                2,
                              )}
                            </span>
                          </div>
                        </Field>
                      )}
                      {field.type === "select" && field.options && (
                        <Field id={`${nodeId}-${field.key}`} label={field.label}>
                          <Select
                            value={(config[field.key] as string) ?? (field.default as string)}
                            onChange={(e) => handleFieldChange(field, e.target.value)}
                            disabled={readOnly}
                          >
                            {field.options.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </Select>
                        </Field>
                      )}
                      {field.type === "checkbox_list" && field.options && (
                        <Field label={field.label}>
                          <div className="space-y-2">
                            {field.options.map((opt) => {
                              const currentValue =
                                (config[field.key] as string[] | string) ??
                                (field.default as string[] | string);
                              const valueArray = Array.isArray(currentValue)
                                ? currentValue
                                : typeof currentValue === "string"
                                  ? currentValue.split(",")
                                  : [];
                              const isChecked = valueArray.includes(String(opt.value));

                              return (
                                <CheckboxField
                                  key={opt.value}
                                  id={`${nodeId}-${field.key}-${opt.value}`}
                                  label={opt.label}
                                  checked={isChecked}
                                  onChange={(checked) => {
                                    const newArray = checked
                                      ? [...valueArray, String(opt.value)]
                                      : valueArray.filter((v) => v !== String(opt.value));
                                    handleFieldChange(field, newArray);
                                  }}
                                />
                              );
                            })}
                          </div>
                        </Field>
                      )}
                    </div>
                  ))}
                </div>
              </div>
            )
          );
        })()}

        <CheckboxField
          id={`${nodeId}-breakpoint`}
          label="Breakpoint"
          checked={hasBreakpoint}
          onChange={() => onBreakpointToggle()}
        />

        {/* Delete */}
        {!readOnly && (
          <Button variant="danger" size="sm" onClick={onDelete}>
            Delete Node
          </Button>
        )}
      </div>
    </div>
  );
}
