import { Button, ConfirmDialog, LoadingSpinner, PageLayout, UpdateTimestamp } from "@ui";
import { AlertCircle, SlidersHorizontal } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";
import { type MatchRule, type MatchRuleCanvas, matchRulesAPI } from "../api/rules";
import { canvasToYaml } from "../features/rules/canvasToYaml";
import { ProgramCanvas } from "../features/rules/ProgramCanvas";
import { useUnsavedChangesGuard } from "../features/rules/useUnsavedChangesGuard";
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
  const [isDirty, setIsDirty] = useState(false);

  const numericId = ruleId ? parseInt(ruleId, 10) : null;
  const isMountedRef = useRef(true);
  const dirtyRef = useRef(false);
  // Bumped on every edit. A save captures the generation at snapshot time and
  // only adopts the server echo (clearing dirty) if nothing changed since —
  // edits made during the in-flight request stay dirty instead of being wiped.
  const editGenerationRef = useRef(0);

  // Router-level block (data router): intercepts sidebar Links, browser
  // back/forward and programmatic navigate alike while dirty.
  const unsavedGuard = useUnsavedChangesGuard(isDirty && !(rule?.is_default ?? false));

  const markPageDirty = useCallback(() => {
    dirtyRef.current = true;
    editGenerationRef.current += 1;
    setIsDirty(true);
  }, []);

  const clearPageDirty = useCallback(() => {
    dirtyRef.current = false;
    setIsDirty(false);
  }, []);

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
    setIsDirty(false);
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

  const handleCanvasChange = useCallback(
    (canvas: MatchRuleCanvas) => {
      markPageDirty();
      setRule((prev) => (prev ? { ...prev, canvas } : prev));
    },
    [markPageDirty],
  );

  const handleNameChange = useCallback(
    (name: string) => {
      markPageDirty();
      setRule((prev) => (prev ? { ...prev, name } : prev));
    },
    [markPageDirty],
  );

  // Canvas-internal edits (drag/connect/configure) report dirty here so poll
  // merges preserve local work even before the canvas reaches this page.
  const handleDirtyChange = useCallback(
    (dirty: boolean) => {
      if (dirty) {
        markPageDirty();
      } else {
        clearPageDirty();
      }
    },
    [markPageDirty, clearPageDirty],
  );

  const handleSave = useCallback(
    async (canvas: MatchRuleCanvas) => {
      if (!rule || !numericId) return;
      // Snapshot identity: name/description/generation at persist time. The
      // canvas remains editable during the request (only the Save button is
      // disabled), so on response we may only adopt the server echo — which
      // re-syncs the canvas via serverCanvasKey and clears dirty — when no
      // edit landed after the snapshot. Otherwise the echo would wipe the
      // newer edits and falsely clear the dirty guard.
      const generationAtSave = editGenerationRef.current;
      const nameAtSave = rule.name;
      const descriptionAtSave = rule.description ?? null;
      setSaving(true);
      try {
        const yamlContent = canvasToYaml(nameAtSave, canvas, descriptionAtSave);
        const updated = await matchRulesAPI.update(numericId, {
          name: nameAtSave,
          yaml_content: yamlContent,
        });
        setLastUpdated(new Date());
        if (editGenerationRef.current !== generationAtSave) {
          // Edited during the flight: keep local state + dirty flag (the
          // canvas keeps the newer edits) and ask for another save.
          toast.warning("Saved — but you kept editing. Save again to keep the latest edits.");
          return;
        }
        setRule(updated);
        clearPageDirty();
        toast.success("Rule saved");
      } catch (err) {
        toast.error(getErrorMessage(err, "Failed to save rule"));
      } finally {
        setSaving(false);
      }
    },
    [rule, numericId, clearPageDirty],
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

  const handleConfirmDiscard = useCallback(() => {
    // Proceed first (completes the blocked navigation), then drop the flag.
    unsavedGuard.confirmDiscard();
    clearPageDirty();
  }, [unsavedGuard, clearPageDirty]);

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

      <ConfirmDialog
        open={unsavedGuard.showConfirm}
        title="Discard unsaved changes?"
        message="You have unsaved edits to this rule. Discard them and leave?"
        confirmLabel="Discard changes"
        variant="danger"
        onConfirm={handleConfirmDiscard}
        onCancel={unsavedGuard.cancelDiscard}
      />
    </PageLayout>
  );
}
