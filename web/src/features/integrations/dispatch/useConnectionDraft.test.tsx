import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  DISPATCH_INTEGRATION,
  makeConnection,
  makeTestResponse,
} from "../../../test/integrations-api";
import { useConnectionDraft } from "./useConnectionDraft";

const fields = DISPATCH_INTEGRATION.config_fields;

function renderDraft(connection = makeConnection()) {
  return renderHook(({ conn }) => useConnectionDraft({ connection: conn, fields }), {
    initialProps: { conn: connection },
  });
}

describe("useConnectionDraft", () => {
  it("seeds the draft from the connection and starts clean", () => {
    const { result } = renderDraft();
    expect(result.current.draft.base_url).toBe("https://dispatch.example.test");
    expect(result.current.draft.project_id).toBe("12");
    expect(result.current.draft.include_ad_hoc).toBe(false);
    expect(result.current.secretDrafts.token).toEqual({ value: "", clear: false });
    expect(result.current.enabled).toBe(true);
    expect(result.current.autoPush).toBe(true);
    expect(result.current.dirty).toBe(false);
    expect(result.current.confirmChangeRequired).toBe(false);
  });

  it("marks the draft dirty and clears its field error when a field changes", () => {
    const { result } = renderDraft();
    act(() => result.current.setFieldErrors({ base_url: "Enter a valid URL" }));
    act(() => result.current.setDraftField("base_url", "https://new.example.test"));
    expect(result.current.draft.base_url).toBe("https://new.example.test");
    expect(result.current.dirty).toBe(true);
    expect(result.current.fieldErrors.base_url).toBeUndefined();
  });

  it("keeps draft-test status options when picking a test-sourced value, drops them otherwise", () => {
    const { result } = renderDraft();
    act(() => result.current.setTestResult(makeTestResponse()));
    expect(result.current.statusOptions.map((option) => option.id)).toEqual([5, 9]);

    act(() => result.current.setDraftField("resolve_status_id", "9"));
    expect(result.current.testResult).not.toBeNull();

    act(() => result.current.setDraftField("project_id", "34"));
    expect(result.current.testResult).toBeNull();
    expect(result.current.statusOptions).toEqual([]);
  });

  it("tracks write-only secret replacement and clear semantics against the baseline", () => {
    const { result } = renderDraft();
    act(() => result.current.setSecretField("token", "replacement"));
    expect(result.current.dirty).toBe(true);
    expect(result.current.secretDrafts.token).toEqual({ value: "replacement", clear: false });

    act(() => result.current.setSecretClear("token", true));
    expect(result.current.secretDrafts.token).toEqual({ value: "", clear: true });
    expect(result.current.dirty).toBe(true);
  });

  it("does not treat clearing an unconfigured secret as a change", () => {
    const { result } = renderDraft(makeConnection({ token_set: false }));
    act(() => result.current.setSecretClear("token", true));
    expect(result.current.dirty).toBe(false);
  });

  it("validates required and bounded fields and builds the coerced config", () => {
    const { result } = renderDraft();
    act(() => result.current.setDraftField("project_id", ""));
    act(() => result.current.setDraftField("min_unique_tracks_per_artist", "0"));

    let built: Record<string, unknown> | null = null;
    act(() => {
      built = result.current.validateAndBuild();
    });
    expect(built).toBeNull();
    expect(result.current.fieldErrors.project_id).toBe("Project ID is required");
    expect(result.current.fieldErrors.min_unique_tracks_per_artist).toBe("Must be at least 1");
    expect(result.current.error).toBe("Fix the highlighted fields before continuing.");

    act(() => result.current.setDraftField("project_id", "34"));
    act(() => result.current.setDraftField("min_unique_tracks_per_artist", "3"));
    act(() => {
      built = result.current.validateAndBuild();
    });
    expect(built).toMatchObject({ project_id: 34, min_unique_tracks_per_artist: 3 });
  });

  it("reseeds on a new server revision but not on an unrelated rerender", () => {
    const { result, rerender } = renderDraft();
    act(() => result.current.setDraftField("base_url", "https://draft.example.test"));

    rerender({ conn: makeConnection() });
    expect(result.current.draft.base_url).toBe("https://draft.example.test");

    rerender({ conn: makeConnection({ revision: 4, base_url: "https://server.example.test" }) });
    expect(result.current.draft.base_url).toBe("https://server.example.test");
    expect(result.current.dirty).toBe(false);
  });

  it("resets to the baseline and drops the draft test result", () => {
    const { result } = renderDraft();
    act(() => result.current.setDraftField("base_url", "https://draft.example.test"));
    act(() => result.current.setTestResult(makeTestResponse()));
    act(() => result.current.resetDraft());
    expect(result.current.draft.base_url).toBe("https://dispatch.example.test");
    expect(result.current.testResult).toBeNull();
    expect(result.current.dirty).toBe(false);
  });

  it("requires confirmation only for changed confirm-on-change fields with a stored baseline", () => {
    const { result } = renderDraft();
    act(() => result.current.setDraftField("project_id", "34"));
    expect(result.current.confirmChangeRequired).toBe(true);

    // Unconfigured connections have no stored value to abandon.
    const unconfigured = renderDraft(makeConnection({ configured: false, project_id: null }));
    act(() => unconfigured.result.current.setDraftField("project_id", "34"));
    expect(unconfigured.result.current.confirmChangeRequired).toBe(false);
  });

  it("applies a saved server connection as the new baseline", () => {
    const { result } = renderDraft();
    act(() => result.current.setDraftField("base_url", "https://draft.example.test"));
    act(() =>
      result.current.applySavedConnection(
        makeConnection({ revision: 4, base_url: "https://saved.example.test" }),
      ),
    );
    expect(result.current.draft.base_url).toBe("https://saved.example.test");
    expect(result.current.dirty).toBe(false);
  });
});
