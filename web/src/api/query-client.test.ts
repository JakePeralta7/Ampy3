import { describe, expect, it } from "vitest";

import { ApiError, shouldRetryQuery } from "./client";
import { createQueryClient } from "./query-client";

describe("createQueryClient defaults (harmonized Gateway/Dispatch/Plogger)", () => {
  it("queries: staleTime 30s, no refetch on focus, shouldRetryQuery; mutations never retry", () => {
    const defaults = createQueryClient().getDefaultOptions();
    expect(defaults.queries?.staleTime).toBe(30_000);
    expect(defaults.queries?.refetchOnWindowFocus).toBe(false);
    expect(defaults.queries?.retry).toBe(shouldRetryQuery);
    expect(defaults.mutations?.retry).toBe(false);
  });
});

describe("shouldRetryQuery", () => {
  it("never retries 4xx ApiErrors, retries transient failures at most twice", () => {
    expect(shouldRetryQuery(0, new ApiError("missing", 404))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError("unauthenticated", 401))).toBe(false);
    const serverError = new ApiError("boom", 500);
    expect(shouldRetryQuery(0, serverError)).toBe(true);
    expect(shouldRetryQuery(1, serverError)).toBe(true);
    expect(shouldRetryQuery(2, serverError)).toBe(false);
    expect(shouldRetryQuery(0, new Error("network down"))).toBe(true);
    expect(shouldRetryQuery(2, new Error("network down"))).toBe(false);
  });
});
