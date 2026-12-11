import { Button, LoadingSpinner, PageLayout, UpdateTimestamp } from "@ui";
import { AlertCircle, SlidersHorizontal } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { type MatchRule, type MatchRuleCanvas, matchRulesAPI } from "../api/rules";
import { canvasToYaml } from "../features/rules/canvasToYaml";
import { ProgramCanvas } from "../features/rules/ProgramCanvas";
import { POLLING_CONFIG } from "../lib/pollingConfig";
import { getErrorMessage } from "../lib/utils";

/** True only for a genuine 404 — the one poll failure that leaves the page. */
export function isNotFoundError(err: unknown): boolean {
  if (typeof err !== "object" || err === null) return false;
  return (err as { status?: unknown }).status === 404;
}

export function RuleProgramPage() {
  const { ruleId } = useParams<{ ruleId: string }>();
  const navigate = useNavigate();

  const [rule, setRule] = useState<MatchRule | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);

  const numericId = ruleId ? parseInt(ruleId, 10) : null;
  const isMountedRef = useRef(true);
  const dirtyRef = useRef(false);

  const fetchRule = useCallback(async () => {
    if (!numericId || !isMountedRef.current) return;
    try {
      const remote = await matchRulesAPI.get(numericId);
      if (!isMountedRef.current) return;
      // Polling refreshes server-owned metadata only. A rule with unsaved
      // edits keeps its local name/canvas/YAML (and updated_at, which keys
      // the canvas server-sync) until the user saves or resets.
      setRule((prev) => {
        if (!prev || !dirtyRef.current) return remote;
        return {
          ...remote,
          name: prev.name,
          description: prev.description,
          yaml_content: prev.yaml_content,
          canvas: prev.canvas,
          updated_at: prev.updated_at,
        };
      });
      setPollError(null);
      setLastUpdated(new Date());
    } catch (err) {
      if (!isMountedRef.current) return;
      if (isNotFoundError(err)) {
        // The rule is gone: leaving is the only sensible action.
        setPollError(null);
        navigate("/settings/matching");
        return;
      }
      // Transient failure: keep the editor (and any unsaved work) alive and
      // surface a persistent inline error with a retry instead of ejecting
      // the user to the rule list mid-edit.
      setPollError(getErrorMessage(err, "Failed to reload rule"));
    }
  }, [numericId, navigate]);

  useEffect(() => {
    isMountedRef.current = true;

    if (!numericId) {
      setLoading(false);
      return;
    }

    dirtyRef.current = false;
    setLoading(true);
    // One GET serves both first load and the first poll tick.
    void fetchRule().finally(() => {
      if (isMountedRef.current) setLoading(false);
    });

    const timer = setInterval(() => {
      void fetchRule();
    }, POLLING_CONFIG.DEFAULT_INTERVAL);

    return () => {
      isMountedRef.current = false;
      clearInterval(timer);
    };
  }, [numericId, fetchRule]);

  const handleRetry = useCallback(() => {
    // Only spin when there is no editor on screen yet: flipping `loading`
    // with a rule loaded would unmount ProgramCanvas and throw away the
    // unsaved canvas edits the retry is meant to preserve.
    if (!rule) setLoading(true);
    void fetchRule().finally(() => {
      if (isMountedRef.current) setLoading(false);
    });
  }, [fetchRule, rule]);

  const handleCanvasChange = useCallback((canvas: MatchRuleCanvas) => {
    dirtyRef.current = true;
    setRule((prev) => (prev ? { ...prev, canvas } : prev));
  }, []);

  const handleNameChange = useCallback((name: string) => {
    dirtyRef.current = true;
    setRule((prev) => (prev ? { ...prev, name } : prev));
  }, []);

  // Canvas-internal edits (drag/connect/configure) report dirty here so poll
  // merges preserve local work even before the canvas reaches this page.
  const handleDirtyChange = useCallback((dirty: boolean) => {
    dirtyRef.current = dirty;
  }, []);

  const handleSave = useCallback(
    async (canvas: MatchRuleCanvas) => {
      if (!rule || !numericId) return;
      setSaving(true);
      try {
        const yamlContent = canvasToYaml(rule.name, canvas, rule.description ?? null);
        const updated = await matchRulesAPI.update(numericId, {
          name: rule.name,
          yaml_content: yamlContent,
        });
        setRule(updated);
        dirtyRef.current = false;
        setLastUpdated(new Date());
        toast.success("Rule saved");
      } catch (err) {
        toast.error(getErrorMessage(err, "Failed to save rule"));
      } finally {
        setSaving(false);
      }
    },
    [rule, numericId],
  );

  const handleClone = useCallback(async () => {
    if (!numericId) return;
    try {
      const cloned = await matchRulesAPI.clone(numericId);
      toast.success(`Cloned as "${cloned.name}"`);
      navigate(`/settings/matching/${cloned.id}`);
    } catch (err) {
      toast.error(getErrorMessage(err, "Failed to clone rule"));
    }
  }, [numericId, navigate]);

  const handleBack = useCallback(() => {
    navigate("/settings/matching");
  }, [navigate]);

  if (loading) {
    return <LoadingSpinner text="Loading rule..." />;
  }

  if (!rule) {
    return (
      <PageLayout
        title="Match rule"
        icon={<SlidersHorizontal size={28} className="text-fg-muted" />}
        subtitle="Rule program canvas"
      >
        <div
          role="alert"
          className="flex items-start gap-2 rounded-sm border border-danger-500/30 bg-danger-500/10 p-3"
        >
          <AlertCircle size={16} className="mt-0.5 shrink-0 text-danger-500" />
          <div className="flex-1">
            <p className="text-sm text-danger-500">
              {pollError ?? "This rule could not be loaded."}
            </p>
            <div className="mt-2 flex gap-2">
              <Button variant="secondary" size="sm" onClick={handleRetry}>
                Retry
              </Button>
              <Button variant="ghost" size="sm" onClick={handleBack}>
                Back to match rules
              </Button>
            </div>
          </div>
        </div>
      </PageLayout>
    );
  }

  return (
    <PageLayout
      title={rule.name}
      icon={<SlidersHorizontal size={28} className="text-fg-muted" />}
      subtitle="Rule program canvas"
    >
      <div className="flex min-h-0 flex-1 flex-col">
        {pollError && (
          <div
            role="alert"
            className="flex items-center gap-2 border-b border-danger-500/30 bg-danger-500/10 px-4 py-2"
          >
            <AlertCircle size={14} className="shrink-0 text-danger-500" />
            <p className="flex-1 text-xs text-danger-500">
              {pollError}. Your unsaved edits are preserved.
            </p>
            <Button variant="secondary" size="xs" onClick={handleRetry}>
              Retry
            </Button>
          </div>
        )}
        <ProgramCanvas
          key={numericId}
          ruleId={numericId}
          ruleName={rule.name}
          isDefault={rule.is_default}
          canvas={rule.canvas || { nodes: [], edges: [] }}
          onCanvasChange={handleCanvasChange}
          onNameChange={handleNameChange}
          onBack={handleBack}
          onSave={handleSave}
          onClone={handleClone}
          saving={saving}
          onDirtyChange={handleDirtyChange}
          serverCanvasKey={`${rule.id}:${rule.updated_at}`}
        />
        <div className="border-t border-border bg-bg-muted p-3 text-xs text-fg-subtle">
          <UpdateTimestamp lastUpdated={lastUpdated} />
        </div>
      </div>
    </PageLayout>
  );
}
