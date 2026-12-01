import { Badge, Button } from "@ui";
import { Copy, Pause, Pencil, Play, Trash2 } from "lucide-react";
import { useCallback, useRef, useState } from "react";
import type { MatchRule } from "../../api/rules";

interface RuleListProps {
  rules: MatchRule[];
  onRuleClick: (ruleId: number) => void;
  onRulesReorder: (order: { id: number; priority: number }[]) => void;
  onDeleteRule: (ruleId: number) => void;
  onToggleActive: (rule: MatchRule) => void;
  onCloneRule: (ruleId: number) => void;
  loading: boolean;
}

export function RuleList({
  rules,
  onRuleClick,
  onRulesReorder,
  onDeleteRule,
  onToggleActive,
  onCloneRule,
  loading,
}: RuleListProps) {
  const [localRules, setLocalRules] = useState<MatchRule[] | null>(null);
  const draggedId = useRef<number | null>(null);

  const displayRules = localRules ?? rules;

  const handleDragStart = useCallback((e: React.DragEvent, ruleId: number) => {
    draggedId.current = ruleId;
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", String(ruleId));
  }, []);

  const handleDragOver = useCallback(
    (e: React.DragEvent, targetIdx: number) => {
      e.preventDefault();
      if (draggedId.current === null) return;

      const firstNonDefaultIdx = displayRules.findIndex((r) => !r.is_default);
      if (targetIdx < firstNonDefaultIdx) return;

      const currentIdx = displayRules.findIndex((r) => r.id === draggedId.current);
      if (currentIdx === -1 || currentIdx === targetIdx) return;

      const reordered = [...displayRules];
      const [removed] = reordered.splice(currentIdx, 1);
      reordered.splice(targetIdx, 0, removed);
      setLocalRules(reordered);
    },
    [displayRules],
  );

  const handleDragEnd = useCallback(() => {
    draggedId.current = null;
    if (localRules) {
      const order = localRules.map((r, i) => ({ id: r.id, priority: i }));
      const currentOrder = rules.map((r) => r.id).join(",");
      const proposedOrder = localRules.map((r) => r.id).join(",");
      if (currentOrder !== proposedOrder) {
        onRulesReorder(order);
      }
      setLocalRules(null);
    }
  }, [localRules, rules, onRulesReorder]);

  if (loading) {
    return (
      <div className="flex items-center justify-center h-full text-sm text-fg-subtle">
        Loading rules...
      </div>
    );
  }

  if (displayRules.length === 0) {
    return (
      <div className="flex items-center justify-center h-full text-sm text-fg-subtle">
        No rules yet. Click "+ Add Rule" to create one.
      </div>
    );
  }

  return (
    <ul className="p-4 space-y-2 overflow-auto">
      {displayRules.map((rule, index) => (
        <li
          key={rule.id}
          draggable={!rule.is_default}
          onDragStart={(e) => handleDragStart(e, rule.id)}
          onDragOver={(e) => handleDragOver(e, index)}
          onDragEnd={handleDragEnd}
          className={`flex items-center gap-3 rounded-lg border bg-bg-surface px-4 py-3 transition-all hover:shadow-md active:shadow-sm ${
            draggedId.current === rule.id ? "border-accent-500 opacity-50" : "border-border"
          } ${rule.is_active ? "" : "opacity-60"}`}
        >
          <button
            type="button"
            onClick={() => onRuleClick(rule.id)}
            aria-label={`Edit rule ${rule.name}`}
            className="flex flex-1 items-center gap-3 text-left"
          >
            {!rule.is_default && (
              <span className="select-none text-lg leading-none text-fg-subtle" aria-hidden="true">
                ⠿
              </span>
            )}

            <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-accent-500 text-xs font-bold text-accent-fg">
              {index + 1}
            </span>

            <span className="flex-1 truncate text-sm font-semibold text-fg">{rule.name}</span>

            <Badge variant={rule.is_active ? "success" : "neutral"}>
              {rule.is_active ? "Active" : "Paused"}
            </Badge>

            <span className="shrink-0 text-xs text-fg-subtle">
              {rule.canvas?.nodes?.length || 0} node
              {(rule.canvas?.nodes?.length || 0) !== 1 ? "s" : ""}
            </span>

            {rule.is_default && (
              <span className="shrink-0 px-1 text-caption font-semibold uppercase tracking-wider text-fg-subtle">
                Default
              </span>
            )}
          </button>

          <div className="flex shrink-0 items-center gap-1">
            <Button
              variant="ghost"
              size="xs"
              icon={rule.is_active ? <Pause size={14} /> : <Play size={14} />}
              onClick={() => onToggleActive(rule)}
              aria-label={rule.is_active ? `Pause ${rule.name}` : `Resume ${rule.name}`}
              title={rule.is_active ? "Pause" : "Resume"}
            />
            <Button
              variant="ghost"
              size="xs"
              icon={<Copy size={14} />}
              onClick={() => onCloneRule(rule.id)}
              aria-label={`Clone ${rule.name}`}
              title="Clone"
            />
            {!rule.is_default && (
              <>
                <Button
                  variant="ghost"
                  size="xs"
                  icon={<Pencil size={14} />}
                  onClick={() => onRuleClick(rule.id)}
                  aria-label={`Edit ${rule.name}`}
                  title="Edit"
                />
                <Button
                  variant="ghost"
                  size="xs"
                  icon={<Trash2 size={14} />}
                  onClick={() => onDeleteRule(rule.id)}
                  aria-label={`Delete ${rule.name}`}
                  title="Delete"
                  className="text-danger-500 hover:bg-danger-500/10"
                />
              </>
            )}
          </div>
        </li>
      ))}
    </ul>
  );
}
