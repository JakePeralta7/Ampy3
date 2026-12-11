import { useCallback, useEffect, useState } from "react";
import { matchRulesAPI } from "../../api/rules";
import { getErrorMessage } from "../../lib/utils";
import { buildNodeDefs, NODE_TYPE_DEFS, type NodeTypeDef } from "./nodeTypes";

export interface UseNodeTypesResult {
  /** Definitions keyed by type (curated fallback until the registry loads). */
  defs: Record<string, NodeTypeDef>;
  /** Backend-registered types, once loaded; null while unknown. */
  types: string[] | null;
  loading: boolean;
  error: string | null;
  refresh: () => Promise<void>;
}

/**
 * Registry-driven node definitions from ``GET /v1/match-rules/nodes``.
 *
 * Seeded with the curated defs so the canvas renders immediately; once the
 * endpoint answers, the palette is restricted to the types the backend
 * actually registered. A failed fetch keeps the curated fallback and reports
 * the error so the palette can offer a retry instead of going silently stale.
 */
export function useNodeTypes(): UseNodeTypesResult {
  const [defs, setDefs] = useState<Record<string, NodeTypeDef>>(NODE_TYPE_DEFS);
  const [types, setTypes] = useState<string[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const response = await matchRulesAPI.getNodeTypes();
      setDefs(buildNodeDefs(response.nodes));
      setTypes(response.nodes.map((node) => node.type));
      setError(null);
    } catch (err) {
      setError(getErrorMessage(err, "Failed to load node types"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  return { defs, types, loading, error, refresh };
}
