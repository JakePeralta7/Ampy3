import { describe, expect, it } from "vitest";

import {
  INFRASTRUCTURE_FIELD_ORDER,
  INFRASTRUCTURE_GROUPS,
  isSettingsConditionActive,
  NETWORK_GROUPS,
  SECURITY_SSO_GROUP,
  settingsGroupState,
} from "./settingsGroups";

describe("settings group metadata", () => {
  it("assigns every infrastructure field to exactly one group", () => {
    const seen = new Set<string>();
    for (const group of INFRASTRUCTURE_GROUPS) {
      expect(group.fields.length).toBeGreaterThan(0);
      for (const field of group.fields) {
        expect(seen.has(field), `${field} appears twice`).toBe(false);
        seen.add(field);
      }
    }
    expect([...seen]).toEqual([...INFRASTRUCTURE_FIELD_ORDER]);
    expect(seen.size).toBe(15);
  });

  it("keeps only the tuning group advanced", () => {
    expect(
      INFRASTRUCTURE_GROUPS.filter((group) => group.advanced).map((group) => group.id),
    ).toEqual(["timeouts-sessions"]);
  });

  it("resolves the network trusted-proxies condition from the proxy toggle", () => {
    const trusted = NETWORK_GROUPS.find((group) => group.id === "trusted-proxies");
    if (!trusted) throw new Error("trusted-proxies group is missing");
    expect(isSettingsConditionActive(trusted, { behind_proxy: false })).toBe(false);
    expect(isSettingsConditionActive(trusted, { behind_proxy: true })).toBe(true);
  });
});

describe("settingsGroupState", () => {
  const retention = INFRASTRUCTURE_GROUPS[0];

  it("requests expansion and counts state for unsaved, error and restart fields", () => {
    const state = settingsGroupState(retention, {
      dirtyFields: ["sync_run_retention_days", "app_url"],
      errors: { retention_batch_size: "too big" },
      restartRequired: ["audit_log_retention_days"],
    });
    expect(state.forceOpen).toBe(true);
    expect(state.counts).toEqual({ unsaved: 1, errors: 1, restart: 1 });
    expect(state.summary).toBe("1 unsaved · 1 restart pending · 1 error");
  });

  it("ignores fields outside the group and stays collapsed when nothing needs attention", () => {
    const state = settingsGroupState(retention, {
      dirtyFields: ["app_url"],
      errors: { oidc_issuer_url: "bad" },
    });
    expect(state.forceOpen).toBe(false);
    expect(state.summary).toBeUndefined();
  });

  it("opens for the hash target and for an active condition, and summarises secrets", () => {
    expect(settingsGroupState(retention, { hashTarget: "retention" }).forceOpen).toBe(true);
    const sso = settingsGroupState(SECURITY_SSO_GROUP, {
      conditionActive: true,
      secrets: { configured: 1, total: 1 },
    });
    expect(sso.forceOpen).toBe(true);
    expect(sso.summary).toBe("1 of 1 secret configured");
  });
});
