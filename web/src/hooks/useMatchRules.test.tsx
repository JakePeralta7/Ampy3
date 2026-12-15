import { QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createQueryClient } from "../api/query-client";
import { type MatchRule, matchRulesAPI } from "../api/rules";
import { useMatchRules } from "./useMatchRules";

vi.mock("../api/rules", () => ({
  matchRulesAPI: {
    list: vi.fn(),
    create: vi.fn(),
    clone: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    reorder: vi.fn(),
    get: vi.fn(),
  },
}));

const toastSuccess = vi.fn();
const toastError = vi.fn();
vi.mock("sonner", () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: (...args: unknown[]) => toastError(...args),
  },
}));

const listMock = vi.mocked(matchRulesAPI.list);
const createMock = vi.mocked(matchRulesAPI.create);
const cloneMock = vi.mocked(matchRulesAPI.clone);
const updateMock = vi.mocked(matchRulesAPI.update);
const deleteMock = vi.mocked(matchRulesAPI.delete);
const reorderMock = vi.mocked(matchRulesAPI.reorder);

function makeRule(id: number, overrides: Partial<MatchRule> = {}): MatchRule {
  return {
    id,
    name: `Rule ${id}`,
    description: null,
    priority: id,
    is_active: true,
    is_default: false,
    yaml_content: `name: Rule ${id}`,
    canvas: { nodes: [], edges: [] },
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    ...overrides,
  };
}

function createTestClient() {
  const client = createQueryClient();
  client.setDefaultOptions({
    queries: { staleTime: 30_000, refetchOnWindowFocus: false, retry: false },
    mutations: { retry: false },
  });
  return client;
}

const clientHolder: { current: ReturnType<typeof createTestClient> } = {
  current: createTestClient(),
};

function Wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={clientHolder.current}>{children}</QueryClientProvider>;
}

function freshWrapper() {
  clientHolder.current = createTestClient();
  return Wrapper;
}

describe("useMatchRules (TanStack)", () => {
  let store: MatchRule[];

  beforeEach(() => {
    vi.clearAllMocks();
    store = [makeRule(1), makeRule(2)];
    listMock.mockImplementation(async () => [...store]);
    createMock.mockImplementation(async (input) => {
      const rule = makeRule(3, { name: input.name, yaml_content: input.yaml_content });
      store = [...store, rule];
      return rule;
    });
    cloneMock.mockResolvedValue(makeRule(4, { name: "Rule 1 copy" }));
    updateMock.mockImplementation(async (id, data) => {
      const rule = makeRule(id, data);
      store = store.map((r) => (r.id === id ? rule : r));
      return rule;
    });
    deleteMock.mockImplementation(async (id) => {
      store = store.filter((r) => r.id !== id);
    });
    reorderMock.mockImplementation(async (order) => {
      const byId = new Map(store.map((r) => [r.id, r]));
      store = order.map((o, i) => ({ ...(byId.get(o.id) as MatchRule), priority: i }));
      return [...store];
    });
  });

  it("loads the rules list", async () => {
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.rules).toHaveLength(2));
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(listMock).toHaveBeenCalledWith(expect.any(AbortSignal));
  });

  it("surfaces a load failure and clears it on a successful fetchRules retry", async () => {
    listMock.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.error).toBe("boom"));
    // Old usePolledResource: loading clears once the load settles with
    // an error (banner + empty list, not an indefinite skeleton).
    expect(result.current.loading).toBe(false);

    const fetched = await act(async () => result.current.fetchRules());
    await waitFor(() => expect(result.current.error).toBeNull());
    expect(fetched).toHaveLength(2);
    expect(result.current.rules).toHaveLength(2);
  });

  it("create invalidates the list and toasts", async () => {
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.rules).toHaveLength(2));

    const createdHolder: { value: MatchRule | null } = { value: null };
    await act(async () => {
      createdHolder.value = await result.current.createRule("New", "yaml");
    });

    expect(createdHolder.value?.id).toBe(3);
    expect(toastSuccess).toHaveBeenCalledWith('Rule "New" created');
    await waitFor(() => expect(result.current.rules).toHaveLength(3));
  });

  it("clone invalidates and toasts with the new name", async () => {
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.rules).toHaveLength(2));

    const clonedHolder: { value: MatchRule | null } = { value: null };
    await act(async () => {
      clonedHolder.value = await result.current.cloneRule(1);
    });

    expect(clonedHolder.value?.name).toBe("Rule 1 copy");
    expect(toastSuccess).toHaveBeenCalledWith('Rule cloned as "Rule 1 copy"');
    expect(cloneMock).toHaveBeenCalledWith(1, undefined);
  });

  it("update failure returns null, toasts, and leaves the list untouched", async () => {
    updateMock.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.rules).toHaveLength(2));

    const listCallsBefore = listMock.mock.calls.length;
    let updated: MatchRule | null = null;
    await act(async () => {
      updated = await result.current.updateRule(1, { is_active: false });
    });

    expect(updated).toBeNull();
    expect(toastError).toHaveBeenCalledWith("boom");
    expect(result.current.rules).toHaveLength(2);
    expect(listMock.mock.calls.length).toBe(listCallsBefore);
  });

  it("delete invalidates the list and toasts", async () => {
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.rules).toHaveLength(2));

    await act(async () => {
      await result.current.deleteRule(1);
    });

    expect(toastSuccess).toHaveBeenCalledWith("Rule deleted");
    await waitFor(() => expect(result.current.rules).toHaveLength(1));
    expect(result.current.rules[0]?.id).toBe(2);
  });

  it("reorder failure toasts and refetches the authoritative list", async () => {
    reorderMock.mockRejectedValueOnce(new Error("boom"));
    const { result } = renderHook(() => useMatchRules(), { wrapper: freshWrapper() });
    await waitFor(() => expect(result.current.rules).toHaveLength(2));

    const listCallsBefore = listMock.mock.calls.length;
    await act(async () => {
      await result.current.reorderRules([{ id: 2 }, { id: 1 }]);
    });

    expect(toastError).toHaveBeenCalledWith("boom");
    expect(listMock.mock.calls.length).toBeGreaterThan(listCallsBefore);
    expect(result.current.rules).toHaveLength(2);
  });
});
