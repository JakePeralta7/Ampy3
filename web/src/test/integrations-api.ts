import type {
  IntegrationConnection,
  IntegrationManagedTask,
  IntegrationOut,
  IntegrationPreviewResponse,
  IntegrationTestResponse,
} from "../api/integrations";

export const DISPATCH_INTEGRATION: IntegrationOut = {
  id: "dispatch",
  display_name: "Dispatch",
  scope: "target",
  capabilities: ["manual_push", "reconcile_after_sync", "test_connection", "track_tasks"],
  config_fields: [
    {
      key: "base_url",
      label: "Dispatch URL",
      type: "url",
      secret: false,
      required: true,
      confirm_on_change: false,
      placeholder: "https://dispatch.example.com",
      hint: "Base URL of your Dispatch instance.",
    },
    {
      key: "project_id",
      label: "Project ID",
      type: "integer",
      secret: false,
      required: true,
      hint: "Dispatch project that receives Ampy3's managed artist tasks.",
      min: 0,
      confirm_on_change: true,
    },
    {
      key: "resolve_status_id",
      label: "Resolve status ID",
      type: "integer",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Done-category status used when an artist is fully matched.",
      min: 0,
      options_source: "draft_test_statuses",
    },
    {
      key: "include_ad_hoc",
      label: "Include ad-hoc syncs",
      type: "boolean",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Reconcile one-off syncs too, not only scheduled ones.",
    },
    {
      key: "allow_private_network",
      label: "Allow private network",
      type: "boolean",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Warning: allows loopback/private addresses for a local Dispatch.",
    },
    {
      key: "allow_insecure_http",
      label: "Allow plain HTTP",
      type: "boolean",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Warning: sends the token over unencrypted HTTP.",
    },
    {
      key: "min_unique_tracks_per_artist",
      label: "Minimum unique tracks per artist",
      type: "integer",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Create an artist task only when this many unique tracks are unmatched.",
      min: 1,
      max: 10,
    },
    {
      key: "track_subtask_mode",
      label: "Track subtasks",
      type: "select",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "off: never; auto: after persistence; always: every unique track.",
      options: ["off", "auto", "always"],
    },
    {
      key: "subtask_after_runs",
      label: "Subtask after runs",
      type: "integer",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Consecutive unmatched runs before auto subtasks are created.",
      min: 1,
    },
    {
      key: "max_track_subtasks",
      label: "Maximum track subtasks",
      type: "integer",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "0 disables the cap.",
      min: 0,
    },
    {
      key: "history_retention_days",
      label: "History retention (days)",
      type: "integer",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "How long resolved pointers and deliveries are kept.",
      min: 1,
    },
    {
      key: "token",
      label: "API token",
      type: "password",
      secret: true,
      required: false,
      confirm_on_change: false,
      placeholder: "Dispatch API token",
      hint: "Write-only: stored encrypted and never shown again.",
    },
  ],
};

export const GENERIC_INTEGRATION: IntegrationOut = {
  id: "acme",
  display_name: "Acme",
  scope: "target",
  capabilities: ["test_connection"],
  config_fields: [
    {
      key: "endpoint",
      label: "Endpoint",
      type: "url",
      secret: false,
      required: true,
      confirm_on_change: false,
      placeholder: "https://acme.example",
      hint: "Base URL of the Acme service.",
    },
    {
      key: "region",
      label: "Region",
      type: "select",
      secret: false,
      required: false,
      confirm_on_change: false,
      options: ["eu", "us"],
    },
    {
      key: "api_key",
      label: "API key",
      type: "password",
      secret: true,
      required: false,
      confirm_on_change: false,
      hint: "Write-only: stored encrypted and never shown again.",
    },
  ],
};

export function makeConnection(
  overrides: Partial<IntegrationConnection> & Record<string, unknown> = {},
): IntegrationConnection {
  const { config: configOverride, ...rest } = overrides;
  const tokenSet = "token_set" in rest ? Boolean(rest.token_set) : true;
  const connection: Record<string, unknown> = {
    integration_id: "dispatch",
    target_id: "Plex",
    target_name: "Plex",
    configured: true,
    enabled: true,
    auto_push: true,
    state: "ok",
    revision: 3,
    base_url: "https://dispatch.example.test",
    project_id: 12,
    project_name: null,
    resolve_status_id: 5,
    resolve_status_name: null,
    secrets_set: { token: tokenSet },
    token_set: tokenSet,
    include_ad_hoc: false,
    allow_private_network: false,
    allow_insecure_http: false,
    min_unique_tracks_per_artist: 1,
    track_subtask_mode: "off",
    subtask_after_runs: 2,
    max_track_subtasks: 20,
    history_retention_days: 365,
    created_by: "owner",
    last_used_at: null,
    last_success_at: "2026-12-17T10:00:00Z",
    last_error_code: null,
    last_error_summary: null,
    managed_task_counts: {},
    last_reconcile: {
      delivery_id: 7,
      kind: "run",
      state: "done",
      attempts: 1,
      error_code: null,
      counts: {},
      skipped: {},
      warnings: [],
      created_at: "2026-12-17T09:59:00Z",
      updated_at: "2026-12-17T10:00:00Z",
    },
    ...rest,
  };
  const storedConfig: Record<string, unknown> = {
    base_url: connection.base_url,
    project_id: connection.project_id,
    resolve_status_id: connection.resolve_status_id,
    include_ad_hoc: connection.include_ad_hoc,
    allow_private_network: connection.allow_private_network,
    allow_insecure_http: connection.allow_insecure_http,
    min_unique_tracks_per_artist: connection.min_unique_tracks_per_artist,
    track_subtask_mode: connection.track_subtask_mode,
    subtask_after_runs: connection.subtask_after_runs,
    max_track_subtasks: connection.max_track_subtasks,
    history_retention_days: connection.history_retention_days,
    ...(configOverride && typeof configOverride === "object"
      ? (configOverride as Record<string, unknown>)
      : {}),
  };
  connection.config = storedConfig;
  return connection as IntegrationConnection;
}

export function makeGenericConnection(
  overrides: Partial<IntegrationConnection> = {},
): IntegrationConnection {
  const connection: IntegrationConnection = {
    integration_id: "acme",
    target_id: "Music",
    target_name: "Music",
    configured: true,
    enabled: true,
    auto_push: true,
    state: "ok",
    revision: 3,
    config: { endpoint: "https://acme.example", region: "eu" },
    secrets_set: { api_key: true },
  };
  return { ...connection, ...overrides };
}

export function makeManagedTask(
  overrides: Partial<IntegrationManagedTask> = {},
): IntegrationManagedTask {
  return {
    id: 1,
    project_id: 12,
    artist_key: "artist:radiohead",
    artist_display: "Radiohead",
    episode: 1,
    dispatch_task_id: 9010,
    dispatch_task_key: "DSP-901",
    last_status_id: 5,
    last_status_category: "done",
    state: "active",
    listed_count: 3,
    correlation_id: "corr-1",
    attempts: 1,
    created_at: "2026-12-17T09:00:00Z",
    updated_at: "2026-12-17T09:05:00Z",
    ...overrides,
  };
}

export function makeTestResponse(
  overrides: Partial<IntegrationTestResponse> = {},
): IntegrationTestResponse {
  return {
    ok: true,
    project_id: 12,
    project_name: "Roadmap",
    resolve_status: {
      id: 5,
      name: "Done",
      category: "done",
      is_default: false,
    },
    statuses: [
      { id: 5, name: "Done", category: "done", is_default: false },
      { id: 9, name: "Manual", category: "manual", is_default: false },
    ],
    error_code: null,
    error_message: null,
    ...overrides,
  };
}

export const LIDARR_INTEGRATION: IntegrationOut = {
  id: "lidarr",
  display_name: "Lidarr",
  scope: "global",
  capabilities: ["manual_push", "preview_push", "test_connection"],
  config_fields: [
    {
      key: "base_url",
      label: "Lidarr URL",
      type: "url",
      secret: false,
      required: true,
      confirm_on_change: true,
      placeholder: "https://lidarr.example.com:8686",
      hint: "Base URL of your Lidarr instance, for example https://lidarr.example.com:8686.",
    },
    {
      key: "api_key",
      label: "API key",
      type: "password",
      secret: true,
      required: false,
      confirm_on_change: false,
      placeholder: "Lidarr API key",
      hint: "Write-only. Find it in Lidarr under Settings → General → Security → API Key. Stored encrypted and never shown again.",
    },
    {
      key: "root_folder_path",
      label: "Root folder",
      type: "select",
      secret: false,
      required: true,
      confirm_on_change: false,
      hint: "Folder where Lidarr creates artist folders. Run Test connection to load folders.",
      options_source: "draft_test_root_folders",
    },
    {
      key: "quality_profile_id",
      label: "Quality profile",
      type: "select",
      secret: false,
      required: true,
      confirm_on_change: false,
      hint: "Quality and upgrade rules Lidarr applies to added artists.",
      options_source: "draft_test_quality_profiles",
    },
    {
      key: "metadata_profile_id",
      label: "Metadata profile",
      type: "select",
      secret: false,
      required: true,
      confirm_on_change: false,
      hint: "Album types and release statuses Lidarr tracks for added artists.",
      options_source: "draft_test_metadata_profiles",
    },
    {
      key: "monitor_option",
      label: "Monitor new artist albums",
      type: "select",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "One-time monitoring choice applied when the artist is added.",
      options: ["all", "future", "missing", "existing", "latest", "first", "none"],
      option_labels: {
        all: "All albums",
        future: "Future albums only",
        missing: "Missing albums",
        existing: "Existing albums",
        latest: "Latest album",
        first: "First album",
        none: "None",
      },
    },
    {
      key: "search_for_missing_albums",
      label: "Start search for missing albums",
      type: "boolean",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Immediately search indexers for monitored missing albums after adding. Can trigger many downloads.",
    },
    {
      key: "allow_private_network",
      label: "Allow private network",
      type: "boolean",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Warning: allows loopback/private addresses for a local Lidarr.",
    },
    {
      key: "allow_insecure_http",
      label: "Allow plain HTTP",
      type: "boolean",
      secret: false,
      required: false,
      confirm_on_change: false,
      hint: "Warning: sends the API key over unencrypted HTTP.",
    },
  ],
};

export function makeLidarrConnection(
  overrides: Partial<IntegrationConnection> & Record<string, unknown> = {},
): IntegrationConnection {
  const { config: configOverride, ...rest } = overrides;
  const connection: Record<string, unknown> = {
    integration_id: "lidarr",
    target_id: "__global__",
    target_name: "All sync targets",
    configured: true,
    enabled: true,
    auto_push: false,
    state: "ok",
    revision: 2,
    config: {
      base_url: "https://lidarr.example.test:8686",
      root_folder_path: "/music",
      quality_profile_id: 2,
      metadata_profile_id: 3,
      monitor_option: "future",
      search_for_missing_albums: false,
      allow_private_network: false,
      allow_insecure_http: false,
    },
    secrets_set: { api_key: true },
    token_set: false,
    created_by: "owner",
    last_used_at: null,
    last_success_at: "2026-12-28T10:00:00Z",
    last_error_code: null,
    last_error_summary: null,
    managed_task_counts: {},
    last_reconcile: null,
    last_add_run: null,
    ...rest,
  };
  const storedConfig = {
    ...(connection.config as Record<string, unknown>),
    ...(configOverride && typeof configOverride === "object"
      ? (configOverride as Record<string, unknown>)
      : {}),
  };
  connection.config = storedConfig;
  return connection as IntegrationConnection;
}

export function makeLidarrTestResponse(
  overrides: Partial<IntegrationTestResponse> = {},
): IntegrationTestResponse {
  return {
    ok: true,
    project_id: null,
    project_name: null,
    resolve_status: null,
    statuses: [],
    error_code: null,
    error_message: null,
    server_version: "3.1.6",
    instance_name: "Lidarr Home",
    root_folders: [{ value: "/music", label: "/music", detail: "Music" }],
    quality_profiles: [{ value: "2", label: "Any", detail: null }],
    metadata_profiles: [{ value: "3", label: "Standard", detail: null }],
    ...overrides,
  };
}

export function makePreviewResponse(
  overrides: Partial<IntegrationPreviewResponse> = {},
): IntegrationPreviewResponse {
  const unmatchedCount = overrides.unmatched_count ?? 0;
  return {
    items: [],
    unmatched_count: unmatchedCount,
    filtered_unmatched_count: unmatchedCount,
    already_in_lidarr_count: 0,
    truncated: false,
    offset: 0,
    page_size: 20,
    q: null,
    ...overrides,
  };
}
