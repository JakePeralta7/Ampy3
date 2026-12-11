import { Button, CheckboxField, Field, Input, Select } from "@ui";
import {
  type CompositeStrategy,
  type ConfigFieldDef,
  genericNodeDef,
  getNodeDef,
  getVisibleConfigFields,
  type NodeTypeDef,
  updateStrategyAt,
} from "./nodeTypes";

interface NodeInspectorProps {
  nodeId: string | null;
  nodeType: string | null;
  /** Registry-resolved definition; falls back to the static registry. */
  nodeDef?: NodeTypeDef;
  nodeName: string;
  config: Record<string, unknown>;
  onNameChange: (name: string) => void;
  onConfigChange: (config: Record<string, unknown>) => void;
  onDelete: () => void;
  onBreakpointToggle: () => void;
  hasBreakpoint: boolean;
  readOnly?: boolean;
}

function resolveInspectorDef(
  nodeType: string | null,
  nodeDef?: NodeTypeDef,
): NodeTypeDef | undefined {
  if (nodeDef) return nodeDef;
  if (!nodeType) return undefined;
  try {
    return getNodeDef(nodeType);
  } catch {
    // A backend type with no curated UI metadata still needs inspecting;
    // show a generic (read-config-as-JSON) def instead of crashing the canvas.
    return genericNodeDef(nodeType);
  }
}

export function NodeInspector({
  nodeId,
  nodeType,
  nodeDef,
  nodeName,
  config,
  onNameChange,
  onConfigChange,
  onDelete,
  onBreakpointToggle,
  hasBreakpoint,
  readOnly = false,
}: NodeInspectorProps) {
  const def = resolveInspectorDef(nodeType, nodeDef);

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
        {/* Header: node type, then the editable display name (persisted as
            the node's `label` in YAML — see canvasToYaml). */}
        <div className="text-xs font-semibold uppercase tracking-wider text-fg-subtle">
          {def.label}
        </div>
        <Field label="Node name">
          <Input
            type="text"
            value={nodeName}
            maxLength={100}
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
                      {field.type === "strategies" && (
                        <StrategyListEditor
                          nodeId={nodeId}
                          strategies={
                            (config[field.key] as CompositeStrategy[] | undefined) ??
                            (field.default as CompositeStrategy[])
                          }
                          readOnly={readOnly}
                          onChange={(strategies) => handleFieldChange(field, strategies)}
                        />
                      )}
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

        {/* Types without curated fields still expose their stored config. */}
        {(!def.configFields || def.configFields.length === 0) && Object.keys(config).length > 0 && (
          <div>
            <div className="mb-2 text-caption font-semibold uppercase tracking-wider text-fg-subtle">
              Configuration
            </div>
            <pre className="text-xs text-fg-muted bg-bg-surface border border-border rounded-sm p-2 overflow-x-auto">
              {JSON.stringify(config, null, 2)}
            </pre>
          </div>
        )}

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

function StrategySlider({
  id,
  label,
  value,
  readOnly,
  onChange,
}: {
  id: string;
  label: string;
  value: number;
  readOnly: boolean;
  onChange: (value: number) => void;
}) {
  return (
    <Field id={id} label={label}>
      <div className="flex items-center gap-2">
        <input
          id={id}
          type="range"
          min={0}
          max={1}
          step={0.05}
          value={value}
          onChange={(e) => onChange(parseFloat(e.target.value))}
          className="flex-1 accent-accent-500"
          disabled={readOnly}
        />
        <span className="w-10 text-right font-mono text-xs text-fg-muted">{value.toFixed(2)}</span>
      </div>
    </Field>
  );
}

/** Editor for match_composite's `strategies` config (fuzzy/album entries). */
function StrategyListEditor({
  nodeId,
  strategies,
  readOnly,
  onChange,
}: {
  nodeId: string;
  strategies: CompositeStrategy[];
  readOnly: boolean;
  onChange: (strategies: CompositeStrategy[]) => void;
}) {
  return (
    <div>
      <div className="mb-2 text-caption font-semibold uppercase tracking-wider text-fg-subtle">
        Strategies
      </div>
      <div className="space-y-3">
        {strategies.map((strategy, index) => {
          const baseId = `${nodeId}-strategies-${index}`;
          const patch = (next: Partial<CompositeStrategy>) =>
            onChange(updateStrategyAt(strategies, index, next));
          return (
            <div
              key={baseId}
              className="rounded-sm border border-border bg-bg-surface p-2 space-y-2"
            >
              <Field id={`${baseId}-type`} label="Strategy type">
                <Select
                  value={strategy.type}
                  onChange={(e) =>
                    patch(
                      e.target.value === "album"
                        ? {
                            type: "album",
                            strategy: strategy.strategy ?? "exact",
                            threshold: strategy.threshold ?? 0.7,
                          }
                        : {
                            type: "fuzzy",
                            title_threshold: strategy.title_threshold ?? 0.75,
                            title_weight: strategy.title_weight ?? 0.6,
                            artist_weight: strategy.artist_weight ?? 0.4,
                          },
                    )
                  }
                  disabled={readOnly}
                >
                  <option value="fuzzy">Fuzzy title + artist</option>
                  <option value="album">Album</option>
                </Select>
              </Field>
              {strategy.type === "fuzzy" && (
                <>
                  <StrategySlider
                    id={`${baseId}-title_threshold`}
                    label="Title threshold"
                    value={strategy.title_threshold ?? 0.75}
                    readOnly={readOnly}
                    onChange={(value) => patch({ title_threshold: value })}
                  />
                  <StrategySlider
                    id={`${baseId}-title_weight`}
                    label="Title weight"
                    value={strategy.title_weight ?? 0.6}
                    readOnly={readOnly}
                    onChange={(value) => patch({ title_weight: value })}
                  />
                  <StrategySlider
                    id={`${baseId}-artist_weight`}
                    label="Artist weight"
                    value={strategy.artist_weight ?? 0.4}
                    readOnly={readOnly}
                    onChange={(value) => patch({ artist_weight: value })}
                  />
                </>
              )}
              {strategy.type === "album" && (
                <>
                  <Field id={`${baseId}-strategy`} label="Album strategy">
                    <Select
                      value={strategy.strategy ?? "exact"}
                      onChange={(e) => patch({ strategy: e.target.value })}
                      disabled={readOnly}
                    >
                      <option value="exact">Exact</option>
                      <option value="contains">Contains</option>
                      <option value="fuzzy">Fuzzy</option>
                    </Select>
                  </Field>
                  <StrategySlider
                    id={`${baseId}-threshold`}
                    label="Threshold"
                    value={strategy.threshold ?? 0.7}
                    readOnly={readOnly}
                    onChange={(value) => patch({ threshold: value })}
                  />
                </>
              )}
              {!readOnly && (
                <Button
                  variant="ghost"
                  size="xs"
                  onClick={() => onChange(strategies.filter((_, i) => i !== index))}
                  disabled={strategies.length <= 1}
                >
                  Remove strategy
                </Button>
              )}
            </div>
          );
        })}
      </div>
      {!readOnly && (
        <Button
          variant="secondary"
          size="xs"
          className="mt-2"
          onClick={() =>
            onChange([...strategies, { type: "album", strategy: "exact", threshold: 0.7 }])
          }
        >
          Add strategy
        </Button>
      )}
    </div>
  );
}
