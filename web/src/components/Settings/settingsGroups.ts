/**
 * Settings group metadata for the Ampy3 Settings surfaces.
 *
 * TODO(EAB-129): Ampy3 has no backend settings-field registry - the settings
 * API returns one flat `SettingsOut` document and each page picks its fields -
 * so group titles, advanced flags and conditional notes live in this app-local
 * map as a documented temporary exception to ADR 0025 S2/S11. Revisit when the
 * backend exposes additive `ui_group`/`advanced`/`visible_when` metadata; see
 * docs/development/settings-ux.md.
 */

export interface SettingsGroupMeta {
  /** Stable id: the DOM id of the group and its hash deep-link target. */
  id: string;
  title: string;
  description?: string;
  fields: readonly string[];
  /** Advanced groups start collapsed (S3) and are titled "Advanced: ...". */
  advanced?: boolean;
  /** The group applies only in this mode (S9); it auto-opens while active. */
  condition?: {
    field: string;
    equals: string | boolean;
    note: string;
  };
  /** Write-only secret fields: their configured state is summarised, never values. */
  secretFields?: readonly string[];
}

export function isSettingsConditionActive(
  group: SettingsGroupMeta,
  values: Readonly<Record<string, unknown>>,
): boolean {
  const condition = group.condition;
  if (!condition) return false;
  return String(values[condition.field] ?? "") === String(condition.equals);
}

export interface SettingsGroupStateInput {
  dirtyFields?: readonly string[];
  errors?: Readonly<Record<string, string | undefined>>;
  restartRequired?: readonly string[];
  hashTarget?: string | null;
  conditionActive?: boolean;
  secrets?: { configured: number; total: number };
}

export interface SettingsGroupState {
  /** Automatic reason to expand (S4); SettingsGroup keeps a manual choice after it. */
  forceOpen: boolean;
  /** Header state text: what the group carries while collapsed. */
  summary: string | undefined;
  counts: { unsaved: number; errors: number; restart: number };
}

/**
 * Compute one group's header state. Unsaved edits, errors, pending restarts,
 * an active condition or the current hash target request expansion; the
 * summary always states what is inside so a collapsed group is honest (S4).
 */
export function settingsGroupState(
  group: SettingsGroupMeta,
  input: SettingsGroupStateInput = {},
): SettingsGroupState {
  const members = new Set(group.fields);
  const dirtyFields = input.dirtyFields ?? [];
  const restartRequired = input.restartRequired ?? [];
  const counts = {
    unsaved: dirtyFields.filter((field) => members.has(field)).length,
    errors: group.fields.filter((field) => Boolean(input.errors?.[field])).length,
    restart: restartRequired.filter((field) => members.has(field)).length,
  };
  const parts: string[] = [];
  if (input.secrets && input.secrets.total > 0) {
    parts.push(
      `${input.secrets.configured} of ${input.secrets.total} secret${
        input.secrets.total === 1 ? "" : "s"
      } configured`,
    );
  }
  if (counts.unsaved > 0) parts.push(`${counts.unsaved} unsaved`);
  if (counts.restart > 0) parts.push(`${counts.restart} restart pending`);
  if (counts.errors > 0) parts.push(`${counts.errors} error${counts.errors === 1 ? "" : "s"}`);
  return {
    forceOpen:
      input.hashTarget === group.id ||
      counts.unsaved > 0 ||
      counts.errors > 0 ||
      counts.restart > 0 ||
      input.conditionActive === true,
    summary: parts.length > 0 ? parts.join(" · ") : undefined,
    counts,
  };
}

const RETENTION_FIELDS = [
  "history_retention_enabled",
  "sync_run_retention_days",
  "audit_log_retention_days",
  "retention_batch_size",
] as const;

export const INFRASTRUCTURE_GROUPS: readonly SettingsGroupMeta[] = [
  {
    id: "retention",
    title: "Retention",
    description:
      "Daily cleanup of old sync runs and audit history. The API/scheduler applies these immediately; Celery workers read them at startup.",
    fields: RETENTION_FIELDS,
  },
  {
    id: "caching-limits",
    title: "Caching & limits",
    description: "Cache lifetimes and the per-request bulk limit; applied immediately.",
    fields: [
      "source_playlist_cache_ttl_seconds",
      "explore_cache_ttl_seconds",
      "max_bulk_operations",
    ],
  },
  {
    id: "timeouts-sessions",
    title: "Timeouts & sessions",
    description:
      "Defaults are safe for normal deployments; tune only when a slow source or a longer session lifetime requires it.",
    fields: ["yt_dlp_timeout", "ytmusic_explore_timeout_seconds", "session_ttl_hours"],
    advanced: true,
  },
  {
    id: "logging",
    title: "Logging",
    description:
      "Startup logging for the API and Celery worker; persisted immediately and applied after both processes restart.",
    fields: ["celery_log_level", "log_format"],
  },
  {
    id: "worker-database",
    title: "Worker & Database",
    description:
      "Worker concurrency and SQLAlchemy pool/statement timeouts; applied when the affected process restarts.",
    fields: ["celery_worker_concurrency", "db_pool_timeout_seconds", "db_statement_timeout_ms"],
  },
];

export const INFRASTRUCTURE_FIELD_ORDER: readonly string[] = INFRASTRUCTURE_GROUPS.flatMap(
  (group) => group.fields,
);

export const SECURITY_SSO_GROUP: SettingsGroupMeta = {
  id: "sso",
  title: "SSO / OpenID Connect",
  description:
    "Optional OIDC sign-in for the single owner. Changes apply immediately after saving; the client secret is encrypted at rest and never displayed.",
  fields: [
    "oidc_enabled",
    "oidc_issuer_url",
    "oidc_client_id",
    "oidc_client_secret",
    "oidc_redirect_uri",
    "oidc_allowed_groups",
  ],
  condition: {
    field: "oidc_enabled",
    equals: true,
    note: "Used when SSO is enabled",
  },
  secretFields: ["oidc_client_secret"],
};

export const NETWORK_GROUPS: readonly SettingsGroupMeta[] = [
  {
    id: "reverse-proxy",
    title: "Reverse proxy",
    description: "Enable when Ampy3 runs behind nginx, Traefik, Cloudflare or a similar proxy.",
    fields: ["behind_proxy"],
  },
  {
    id: "trusted-proxies",
    title: "Trusted proxies",
    description: "One CIDR range per line. Only these peers may supply X-Forwarded-For.",
    fields: ["trusted_proxies"],
    condition: {
      field: "behind_proxy",
      equals: true,
      note: "Used when Behind a reverse proxy is enabled",
    },
  },
];
