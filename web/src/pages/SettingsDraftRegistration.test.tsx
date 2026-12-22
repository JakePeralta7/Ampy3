import { render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { useSources } from "../hooks/useSources";
import { useTargets } from "../hooks/useTargets";
import { SourcesPage } from "./Sources";
import { TargetsPage } from "./Targets";

vi.mock("../components/Settings/SettingsDraftGuard", () => ({
  useRegisterSettingsDraft: vi.fn(),
}));
vi.mock("../hooks/useSources", () => ({ useSources: vi.fn() }));
vi.mock("../hooks/useTargets", () => ({ useTargets: vi.fn() }));

const registerMock = vi.mocked(useRegisterSettingsDraft);
const useSourcesMock = vi.mocked(useSources);
const useTargetsMock = vi.mocked(useTargets);

const SOURCE_BASE = {
  values: {},
  original: {},
  authSet: false,
  loading: false,
  saving: false,
  testing: false,
  testResult: null,
  hasChanges: false,
  setField: vi.fn(),
  testAuth: vi.fn(async () => {}),
  save: vi.fn(async () => {}),
  lastUpdated: null,
  error: null,
  refresh: vi.fn(async () => null),
};

const TARGET_BASE = {
  targets: [
    {
      id: "Plex",
      name: "Plex",
      display_name: "Plex",
      required_keys: ["plex_host"],
      sensitive_keys: ["plex_token"],
      config_fields: [
        { key: "plex_host", label: "Plex host", type: "text", sensitive: false, required: true },
        { key: "plex_token", label: "Token", type: "password", sensitive: true, required: false },
      ],
    },
  ],
  values: { plex_host: "http://plex:32400" },
  original: { plex_host: "http://plex:32400" },
  loading: false,
  saving: false,
  configuredById: { Plex: true },
  testingById: {},
  testResultById: {},
  setField: vi.fn(),
  testConnection: vi.fn(async () => {}),
  save: vi.fn(async () => {}),
  lastUpdated: null,
  error: null,
  refresh: vi.fn(async () => null),
};

describe("inline Settings drafts register with the leave guard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("registers the Sources page draft (typed auth included) with its discard", () => {
    const discard = vi.fn();
    useSourcesMock.mockReturnValue({ ...SOURCE_BASE, hasChanges: true, discard } as never);

    render(<SourcesPage />);

    expect(registerMock).toHaveBeenCalledWith("sources", "Source settings", true, discard);
  });

  it("registers every Targets card draft with that card's discard", () => {
    const discard = vi.fn();
    useTargetsMock.mockReturnValue({ ...TARGET_BASE, discard } as never);

    render(<TargetsPage />);

    expect(registerMock).toHaveBeenCalledWith(
      "target-Plex",
      "Plex settings",
      false,
      expect.any(Function),
    );
    const registeredDiscard = registerMock.mock.calls[0][3];
    registeredDiscard();
    expect(discard).toHaveBeenCalledWith("Plex");
  });
});
