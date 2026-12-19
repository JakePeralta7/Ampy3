import { apiDelete, apiGet, apiPost, apiPut } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export interface MatchRuleNode {
  id: string;
  type: string;
  position: { x: number; y: number };
  label?: string;
  config: Record<string, unknown>;
}

export interface MatchRuleEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string;
  targetHandle?: string;
}

export interface MatchRuleCanvas {
  nodes: MatchRuleNode[];
  edges: MatchRuleEdge[];
}

export interface MatchRule {
  id: number;
  name: string;
  description?: string | null;
  priority: number;
  is_active: boolean;
  is_default: boolean;
  yaml_content: string;
  canvas: MatchRuleCanvas; // Auto-generated from yaml_content on load
  errors?: string[]; // Set when the stored YAML cannot be rendered
  created_at: string;
  updated_at: string;
}

/** A node type the backend registry can execute, with its capabilities. */
export type NodeTypeDescriptor = Schemas["NodeTypeOut"];

/** Node types available for building rules. */
export type NodeTypesResponse = Schemas["MatchRuleNodesResponse"];

export interface RuleTemplateResponse {
  yaml_content: string;
}

export interface TestStep {
  node_id: string;
  node_type: string;
  config: Record<string, unknown>;
  inputs: Record<string, unknown>;
  outputs: Record<string, unknown>;
}

export interface TestRuleTrace {
  rule_id: number;
  rule_name: string;
  rule_priority: number;
  steps: TestStep[];
  error?: string;
}

export interface TestMatchResult {
  rule_id: number;
  rule_name: string;
  rule_priority: number;
  matched: boolean;
  result: Record<string, unknown> | null;
  error?: string;
}

export interface TestResponse {
  traces: TestRuleTrace[];
  matches: TestMatchResult[];
  match_results: Record<string, unknown>[];
}

export interface TrackTestInput {
  title?: string;
  artist_name?: string;
  album_name?: string;
  duration_ms?: number;
  source_id?: string;
}

export const matchRulesAPI = {
  list: (signal?: AbortSignal) => apiGet<MatchRule[]>("/v1/match-rules", { signal }),

  // Node types are owned by the backend registry, so the canvas cannot offer
  // a type the validator rejects.
  getNodeTypes: () => apiGet<NodeTypesResponse>("/v1/match-rules/nodes"),

  // A valid starter rule, generated from the backend schema.
  getTemplate: () => apiGet<RuleTemplateResponse>("/v1/match-rules/template"),

  get: (id: number, signal?: AbortSignal) => apiGet<MatchRule>(`/v1/match-rules/${id}`, { signal }),

  create: (data: { name: string; yaml_content: string }) =>
    apiPost<MatchRule>("/v1/match-rules", data),

  clone: (id: number, data?: { name?: string }) =>
    apiPost<MatchRule>(`/v1/match-rules/${id}/clone`, data ?? {}),

  update: (
    id: number,
    data: {
      name?: string;
      is_active?: boolean;
      yaml_content?: string;
    },
  ) => apiPut<MatchRule>(`/v1/match-rules/${id}`, data),

  delete: (id: number) => apiDelete(`/v1/match-rules/${id}`),

  reorder: (order: { id: number }[]) => apiPut<MatchRule[]>("/v1/match-rules/reorder", order),

  test: (track: TrackTestInput, ruleIds?: number[], targetId?: string) =>
    apiPost<TestResponse>("/v1/match-rules/test", {
      track,
      rule_ids: ruleIds,
      target_id: targetId,
    }),
};
