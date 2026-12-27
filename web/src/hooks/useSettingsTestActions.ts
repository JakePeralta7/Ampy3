/**
 * Per-card connection-test state shared by the polled settings screens
 * (Sources and Targets): tracks in-flight flags and pass/fail results by card
 * id, maps API failures to a failed result + toast, and lets a field edit or
 * discard clear the affected card's stale result.
 */

import { useCallback, useRef, useState } from "react";
import { toast } from "sonner";
import type { TargetTestResult } from "../api/settings";
import { getErrorMessage } from "../lib/utils";

export type SettingsTestResult = "pass" | "fail" | null;

export interface UseSettingsTestActionsOptions {
  run: (id: string) => Promise<TargetTestResult>;
}

export interface UseSettingsTestActionsReturn {
  testingById: Record<string, boolean>;
  testResultById: Record<string, SettingsTestResult>;
  runTest: (id: string) => Promise<void>;
  clearTestResult: (id: string) => void;
}

export function useSettingsTestActions({
  run,
}: UseSettingsTestActionsOptions): UseSettingsTestActionsReturn {
  const [testingById, setTestingById] = useState<Record<string, boolean>>({});
  const [testResultById, setTestResultById] = useState<Record<string, SettingsTestResult>>({});
  const runRef = useRef(run);
  runRef.current = run;

  const clearTestResult = useCallback((id: string) => {
    setTestResultById((prev) => ({ ...prev, [id]: null }));
  }, []);

  const runTest = useCallback(async (id: string) => {
    setTestingById((prev) => ({ ...prev, [id]: true }));
    setTestResultById((prev) => ({ ...prev, [id]: null }));
    try {
      const result = await runRef.current(id);
      setTestResultById((prev) => ({ ...prev, [id]: result.ok ? "pass" : "fail" }));
      if (!result.ok) toast.error(result.error ?? "Connection failed");
    } catch (err) {
      setTestResultById((prev) => ({ ...prev, [id]: "fail" }));
      toast.error(getErrorMessage(err, "Test failed"));
    } finally {
      setTestingById((prev) => ({ ...prev, [id]: false }));
    }
  }, []);

  return { testingById, testResultById, runTest, clearTestResult };
}
