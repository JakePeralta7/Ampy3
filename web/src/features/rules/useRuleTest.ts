/**
 * Test-track matching state machine for the rule TestPanel: the track inputs,
 * the in-flight request, the response, expanded trace/step keys and the
 * derived match counts.
 */

import { useCallback, useState } from "react";
import { matchRulesAPI, type TestResponse, type TrackTestInput } from "../../api/rules";
import { TARGET_PLEX } from "../../lib/constants";
import { getErrorMessage } from "../../lib/utils";

interface UseRuleTestArgs {
  ruleId: number | null;
}

export function useRuleTest({ ruleId }: UseRuleTestArgs) {
  const [title, setTitle] = useState("");
  const [artist, setArtist] = useState("");
  const [album, setAlbum] = useState("");
  const [targetId, setTargetId] = useState<string>(TARGET_PLEX);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<TestResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedTraces, setExpandedTraces] = useState<Set<number>>(new Set());
  const [expandedSteps, setExpandedSteps] = useState<Set<string>>(new Set());

  const toggleStep = useCallback((stepKey: string) => {
    setExpandedSteps((prev) => {
      const next = new Set(prev);
      if (next.has(stepKey)) next.delete(stepKey);
      else next.add(stepKey);
      return next;
    });
  }, []);

  const toggleTrace = useCallback((traceRuleId: number) => {
    setExpandedTraces((prev) => {
      const next = new Set(prev);
      if (next.has(traceRuleId)) next.delete(traceRuleId);
      else next.add(traceRuleId);
      return next;
    });
  }, []);

  const handleRun = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const track: TrackTestInput = { title, artist_name: artist, album_name: album || undefined };
      const ruleIds = ruleId ? [ruleId] : undefined;
      const res = await matchRulesAPI.test(track, ruleIds, targetId);
      setResult(res);
      setExpandedTraces(new Set(res.matches?.length ? res.matches.map((m) => m.rule_id) : []));
    } catch (e) {
      const message = getErrorMessage(e, "Test request failed");
      setError(message);
      setResult(null);
    } finally {
      setLoading(false);
    }
  }, [title, artist, album, ruleId, targetId]);

  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === "Enter" && title && !loading) {
        handleRun();
      }
    },
    [title, loading, handleRun],
  );

  const handleClear = useCallback(() => {
    setResult(null);
    setError(null);
    setExpandedTraces(new Set());
  }, []);

  /** Fill the track inputs from a picked unmatched track. */
  const applyTrack = useCallback(
    (track: {
      source_title?: string | null;
      source_artist?: string | null;
      source_album?: string | null;
    }) => {
      setTitle(track.source_title || "");
      setArtist(track.source_artist || "");
      setAlbum(track.source_album || "");
    },
    [],
  );

  const matchedCount = result?.matches?.filter((m) => m.matched).length ?? 0;
  const totalRules = result?.matches?.length ?? 0;
  const hasResults = result !== null;

  return {
    title,
    setTitle,
    artist,
    setArtist,
    album,
    setAlbum,
    targetId,
    setTargetId,
    loading,
    result,
    error,
    expandedTraces,
    expandedSteps,
    toggleStep,
    toggleTrace,
    handleRun,
    handleKeyDown,
    handleClear,
    applyTrack,
    matchedCount,
    totalRules,
    hasResults,
  };
}

export type RuleTestState = ReturnType<typeof useRuleTest>;
