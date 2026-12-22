import { Button, ConfirmDialog } from "@ui";
import { Beaker, Plus, SlidersHorizontal } from "lucide-react";
import { useCallback, useState } from "react";
import { useNavigate } from "react-router-dom";
import { type MatchRule, matchRulesAPI } from "../api/rules";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { RuleList } from "../features/rules/RuleList";
import { TestPanel } from "../features/rules/TestPanel";
import { useMatchRules } from "../hooks/useMatchRules";

/**
 * Last-resort starter rule if the template endpoint is unreachable.
 *
 * The canonical template comes from the backend so it always validates; this
 * copy only exists so rule creation still works while the API is degraded.
 */
const FALLBACK_STARTER_YAML = `name: "New Rule"
nodes:
  source:
    type: track_source
  search:
    type: search
    config:
      fields:
        - search_title
        - search_artist
  match:
    type: match_composite
    config:
      strategies:
        - type: fuzzy
          title_threshold: 0.75
      require_all: false
  output:
    type: match_output
edges:
  - from: source
    to: search
  - from: search
    to: match
    source_handle: out
    target_handle: candidates
  - from: match
    to: output
`;

export function MatchRulesPage() {
  const navigate = useNavigate();
  const {
    rules,
    loading,
    createRule,
    cloneRule,
    updateRule,
    deleteRule,
    reorderRules,
    error,
    fetchRules,
  } = useMatchRules();
  const [showTest, setShowTest] = useState(false);
  const [deleteConfirmRuleId, setDeleteConfirmRuleId] = useState<number | null>(null);

  const handleRuleClick = useCallback(
    (ruleId: number) => {
      navigate(`/settings/matching/${ruleId}`);
    },
    [navigate],
  );

  const handleAddRule = useCallback(async () => {
    const name = `Rule ${rules.length + 1}`;
    let yaml = FALLBACK_STARTER_YAML;
    try {
      const template = await matchRulesAPI.getTemplate();
      if (template.yaml_content)
        yaml = template.yaml_content.replace(/^name:.*$/m, `name: "${name}"`);
    } catch {
      // Degraded API: fall back to the bundled template.
    }
    const rule = await createRule(name, yaml);
    if (rule) {
      navigate(`/settings/matching/${rule.id}`);
    }
  }, [rules.length, createRule, navigate]);

  const handleCloneRule = useCallback(
    async (ruleId: number) => {
      const rule = await cloneRule(ruleId);
      if (rule) {
        navigate(`/settings/matching/${rule.id}`);
      }
    },
    [cloneRule, navigate],
  );

  const handleDeleteRule = useCallback((ruleId: number) => {
    setDeleteConfirmRuleId(ruleId);
  }, []);

  const confirmDeleteRule = useCallback(async () => {
    if (deleteConfirmRuleId === null) return;
    await deleteRule(deleteConfirmRuleId);
    setDeleteConfirmRuleId(null);
  }, [deleteConfirmRuleId, deleteRule]);

  const handleReorder = useCallback(
    async (order: { id: number }[]) => {
      await reorderRules(order);
    },
    [reorderRules],
  );

  const handleToggleActive = useCallback(
    async (rule: MatchRule) => {
      await updateRule(rule.id, { is_active: !rule.is_active });
    },
    [updateRule],
  );

  return (
    <SettingsPageLayout
      title="Match Rules"
      icon={<SlidersHorizontal size={28} className="text-fg-muted" />}
      subtitle={`Configure matching rules • ${rules.length} rule${rules.length !== 1 ? "s" : ""}`}
      actions={
        <>
          <Button
            variant="secondary"
            size="xs"
            icon={<Beaker size={12} />}
            onClick={() => setShowTest(!showTest)}
          >
            {showTest ? "Hide Test" : "Test Matching"}
          </Button>
          <Button variant="primary" size="xs" icon={<Plus size={12} />} onClick={handleAddRule}>
            Add Rule
          </Button>
        </>
      }
    >
      {error && (
        <div className="mb-4">
          <ErrorBanner error={error} onRetry={() => void fetchRules()} />
        </div>
      )}
      <RuleList
        rules={rules}
        onRuleClick={handleRuleClick}
        onRulesReorder={handleReorder}
        onDeleteRule={handleDeleteRule}
        onToggleActive={handleToggleActive}
        onCloneRule={handleCloneRule}
        loading={loading}
      />

      {showTest && <TestPanel ruleId={null} />}

      <ConfirmDialog
        open={deleteConfirmRuleId !== null}
        title="Delete rule"
        message="Delete this rule?"
        confirmLabel="Delete"
        variant="danger"
        onConfirm={confirmDeleteRule}
        onCancel={() => setDeleteConfirmRuleId(null)}
      />
    </SettingsPageLayout>
  );
}
