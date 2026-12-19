import { ApiError } from "@ui/lib/http";
import {
  createQueryClient as createSharedQueryClient,
  shouldRetryQuery,
} from "@ui/lib/query-client";
import { describe, expect, it } from "vitest";

import { createQueryClient } from "./query-client";

describe("createQueryClient (app seam over the shared fleet defaults)", () => {
  it("re-exports the shared client with no Ampy3 override", () => {
    expect(createQueryClient).toBe(createSharedQueryClient);

    const defaults = createQueryClient().getDefaultOptions();
    expect(defaults.queries?.staleTime).toBe(30_000);
    expect(defaults.queries?.refetchOnWindowFocus).toBe(false);
    expect(defaults.queries?.retry).toBe(shouldRetryQuery);
    expect(defaults.queries?.gcTime).toBeUndefined();
    expect(defaults.mutations?.retry).toBe(false);
  });

  it("passes the documented gcTime escape hatch through", () => {
    const client = createQueryClient({ gcTime: 60_000 });

    expect(client.getDefaultOptions().queries?.gcTime).toBe(60_000);
  });
});

describe("shouldRetryQuery (shared predicate)", () => {
  it("never retries 4xx ApiErrors, retries transient failures at most twice", () => {
    expect(shouldRetryQuery(0, new ApiError({ status: 404, message: "missing" }))).toBe(false);
    expect(shouldRetryQuery(0, new ApiError({ status: 401, message: "unauthenticated" }))).toBe(
      false,
    );
    const serverError = new ApiError({ status: 500, message: "boom" });
    expect(shouldRetryQuery(0, serverError)).toBe(true);
    expect(shouldRetryQuery(1, serverError)).toBe(true);
    expect(shouldRetryQuery(2, serverError)).toBe(false);
    expect(shouldRetryQuery(0, new Error("network down"))).toBe(true);
    expect(shouldRetryQuery(2, new Error("network down"))).toBe(false);
  });
});
