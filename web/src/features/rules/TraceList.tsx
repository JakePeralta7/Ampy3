import {
  AlertCircle,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Eye,
  EyeOff,
  GitCompare,
  Search,
} from "lucide-react";
import type { TestRuleTrace } from "../../api/rules";
import { isMatchNodeType } from "./nodeTypes";

interface TraceListProps {
  traces: TestRuleTrace[];
  expandedTraces: Set<number>;
  expandedSteps: Set<string>;
  onToggleTrace: (ruleId: number) => void;
  onToggleStep: (stepKey: string) => void;
}

/** Per-rule execution traces with expandable step inputs/outputs/config. */
export function TraceList({
  traces,
  expandedTraces,
  expandedSteps,
  onToggleTrace,
  onToggleStep,
}: TraceListProps) {
  if (traces.length === 0) return null;
  return (
    <div className="space-y-1">
      <div className="text-xs font-medium text-fg-subtle uppercase tracking-wider px-1">
        Execution Traces
      </div>
      {traces.map((trace) => {
        const isExpanded = expandedTraces.has(trace.rule_id);
        const hasMatch = trace.steps.some(
          (s) => isMatchNodeType(s.node_type) && s.outputs?.out != null,
        );
        return (
          <div
            key={trace.rule_id}
            className="bg-bg-surface rounded-lg border border-border overflow-hidden"
          >
            <button
              type="button"
              onClick={() => onToggleTrace(trace.rule_id)}
              className="w-full flex items-center justify-between px-3 py-2 text-xs hover:bg-bg-muted transition-colors duration-fast focus-ring"
              aria-expanded={isExpanded}
            >
              <div className="flex items-center gap-2">
                {isExpanded ? (
                  <ChevronDown size={12} className="text-fg-subtle" />
                ) : (
                  <ChevronRight size={12} className="text-fg-subtle" />
                )}
                <span className="font-medium text-fg-muted">{trace.rule_name}</span>
                <span
                  className={`text-xs font-medium px-1.5 py-0.5 rounded-sm ${
                    hasMatch
                      ? "bg-success-500/10 text-success-500 border border-success-500/20"
                      : "bg-danger-500/10 text-danger-500 border border-danger-500/20"
                  }`}
                >
                  {hasMatch ? "Matched" : "No match"}
                </span>
                <span className="text-fg-subtle">{trace.steps.length} steps</span>
              </div>
              {trace.error && <AlertCircle size={12} className="text-danger-500 shrink-0" />}
            </button>
            {isExpanded && trace.steps.length > 0 && (
              <div className="border-t border-border divide-y divide-border">
                {trace.steps.map((step, i) => {
                  const stepKey = `${trace.rule_id}-${step.node_id}`;
                  const isStepExpanded = expandedSteps.has(stepKey);
                  const stepOut = step.outputs?.out;
                  const hasStepData =
                    stepOut != null && !(Array.isArray(stepOut) && stepOut.length === 0);
                  const isMatch = isMatchNodeType(step.node_type);
                  return (
                    <div key={step.node_id}>
                      <button
                        type="button"
                        onClick={() => onToggleStep(stepKey)}
                        aria-expanded={isStepExpanded}
                        className="w-full flex items-center gap-2 px-3 py-1.5 text-xs hover:bg-bg-muted/50 transition-colors duration-fast focus-ring"
                      >
                        <span className="text-fg-subtle w-4 text-right shrink-0">{i + 1}.</span>
                        {isMatch ? (
                          <GitCompare size={11} className="text-accent-500 shrink-0" />
                        ) : step.node_type === "search" || step.node_type === "plex_search" ? (
                          <Search size={11} className="text-accent-500 shrink-0" />
                        ) : null}
                        <span
                          className={`font-medium shrink-0 ${
                            isMatch ? "text-accent-500" : "text-fg-muted"
                          }`}
                        >
                          {step.node_type}
                        </span>
                        {isMatch && hasStepData && (
                          <span className="text-success-500 flex items-center gap-1">
                            <CheckCircle2 size={10} /> Matched
                          </span>
                        )}
                        {isMatch && !hasStepData && (
                          <span className="text-danger-500">No data</span>
                        )}
                        {!isMatch &&
                          (step.node_type === "search" || step.node_type === "plex_search") && (
                            <span className="text-fg-subtle">
                              {Array.isArray(stepOut) ? stepOut.length : 0} results
                            </span>
                          )}
                        <span className="ml-auto text-fg-subtle">
                          {isStepExpanded ? <EyeOff size={11} /> : <Eye size={11} />}
                        </span>
                      </button>
                      {isStepExpanded && (
                        <div className="px-6 pb-2 space-y-1.5">
                          {Object.keys(step.inputs || {}).length > 0 && (
                            <div>
                              <div className="text-xs font-medium text-fg-subtle uppercase tracking-wider">
                                Inputs
                              </div>
                              <pre className="text-xs text-fg-muted bg-bg-muted p-1.5 rounded-sm overflow-x-auto max-h-32 overflow-y-auto">
                                {formatStepValue(step.inputs)}
                              </pre>
                            </div>
                          )}
                          {step.outputs != null && Object.keys(step.outputs).length > 0 && (
                            <div>
                              <div className="text-xs font-medium text-fg-subtle uppercase tracking-wider">
                                Outputs
                              </div>
                              <pre className="text-xs text-fg-muted bg-bg-muted p-1.5 rounded-sm overflow-x-auto max-h-32 overflow-y-auto">
                                {formatStepValue(step.outputs)}
                              </pre>
                            </div>
                          )}
                          {step.config != null && Object.keys(step.config).length > 0 && (
                            <div>
                              <div className="text-xs font-medium text-fg-subtle uppercase tracking-wider">
                                Config
                              </div>
                              <pre className="text-xs text-fg-muted bg-bg-muted p-1.5 rounded-sm overflow-x-auto max-h-32 overflow-y-auto">
                                {formatStepValue(step.config)}
                              </pre>
                            </div>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function formatStepValue(val: unknown): string {
  if (val === null || val === undefined) return "";
  if (typeof val === "string") return val.length > 200 ? `${val.slice(0, 200)}...` : val;
  if (typeof val === "number" || typeof val === "boolean") return String(val);
  if (Array.isArray(val)) {
    if (val.length === 0) return "[]";
    if (val.length > 3) {
      return `${JSON.stringify(val.slice(0, 3), null, 2)}\n… and ${val.length - 3} more`;
    }
    return JSON.stringify(val, null, 2);
  }
  const str = JSON.stringify(val, null, 2);
  return str.length > 500 ? `${str.slice(0, 500)}\n… (truncated)` : str;
}
