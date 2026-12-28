# Settings UX contract (ADR 0025)

The Settings surfaces follow the ecosystem Settings UX contract
(`S1-S12` in the master hub's `docs/pattern-unification/settings-ux-contract.md`,
accepted as ADR 0025). Each app keeps its own store, API and secret handling;
only the presentation and interaction surface is shared.

## Structure

- Ten route-backed destinations under `/settings` (Sources, Targets, Match Rules,
  Network, Infrastructure, Security, API Tokens, Server, Connections, Trusted
  CAs). The desktop sidebar is the primary navigation; below `md` a section
  selector (`SettingsNavSelect`) provides the same ten destinations. There is no
  second Settings navigation level (no tab bar inside a page). Trusted CAs is
  lazy-loaded with a `SettingsPageLayout` suspense fallback, uses
  `DataTable`/`renderCard` mobile reflow, dialogs and the shared `FileDropZone`,
  and has axe/mobile-320 coverage.
- Every Settings page renders `Settings > <page>` breadcrumbs, including the
  nested rule editor at `/settings/matching/:ruleId` (`Settings > Match rules > <rule>`).
- Headings are `h2` under the page `h1` (group disclosures and section cards);
  only a group nested inside another group (the trusted-proxies group) drops
  to `h3`.
- The **save unit is the page**: Save writes the page's form and Discard resets
  exactly that unit. There is no cross-page draft, so a separate "Discard all"
  lives in the leave guard shown when navigating away with unsaved changes
  (including a typed or cleared write-only secret). Sources and Targets inline
  drafts (auth headers, target API keys, timeouts) register with the same guard
  and expose Discard: Sources per page, Targets per connection card (each card
  is its own save unit).

## Shared primitives

`@jakeperalta7/ui-components` 2.5.2 supplies:

- `SettingsGroup` - accessible disclosure card used for Infrastructure groups,
  the conditional SSO group on Security and the conditional trusted-proxies
  group on Network. Advanced groups start collapsed (`Advanced: <title>`), a
  group's header summarises unsaved/error/restart/secret state, and a hash target
  or an attention state requests expansion. A manual collapse is remembered.
- `SettingsSaveBar` - sticky page action bar with dirty summary and Discard;
  full-width buttons on small screens.
- `SettingsNavSelect` - the mobile section selector.
- `fieldErrorsToSummaryItems` - field-keyed errors to `ErrorSummary` items with
  links to the matching control. `SettingsErrorSummary` wraps it: activating an
  item also expands a group the user had manually collapsed, since the shared
  disclosure deliberately lets a manual choice win over `forceOpen`.

## Known deviations

- Connection cards use `SettingsSaveBar sticky={false}`. Connections renders
  one save unit per connection card (several per integration; a `global`
  integration still has one card per connection), so a stack of sticky bars
  would cover the page; the bar stays with its card instead.

## Connection renderers

Connections are integration-metadata-driven. `GET /v1/integrations` returns each
integration's `id`, `display_name`, `scope` (`target` or `global`),
`config_fields` and `capabilities`, and `IntegrationConnectionOut` carries
`secrets_set` (declared sensitive key → stored flag) plus the legacy `token_set`
projection and optional typed Dispatch fields. Target-scoped integrations list
one row per sync target; a `global` integration lists one card (`All sync
targets`, reserved target id `__global__`) shared by all targets.
`web/src/features/integrations/rendererRegistry.ts` is an immutable
composition-root lookup mapping integration ids to typed renderer components;
`pages/ConnectionsSettings.tsx` injects/propagates the registry and falls back
to `GenericConnectionCard` for any unregistered id (never an error). The
generic card renders fields from `config_fields`, derives secret configured
state from `secrets_set` and operability from declared secret/required metadata,
and gates test/push/retry operations on declared `capabilities` (disconnect
follows configured state); its status/test copy is capability-neutral.
`options_source` select fields (for example `draft_test_root_folders`,
`draft_test_quality_profiles`, `draft_test_metadata_profiles`) are populated
from a draft connection-test response without integration-id branches: a unique
option auto-selects, multiple options show a warning and require a choice, a
stale saved value is labelled as not found and blocks save, and editing
connection-defining fields invalidates the test result. Integration ids are
open strings; custom presentation (for example
`dispatch/ConnectionCard`, which adds Dispatch copy, project/resolve-status
test details and track-tasks management, and `lidarr/ConnectionCard`, which
adds Lidarr copy, draft-test option warnings and a link to the dedicated
`/missing-artists` page) is wired at the registry composition root, not in the
page. The page must not import `features/integrations/dispatch/*` or
`features/integrations/lidarr/*` directly; a source-scan test enforces that
boundary. Lidarr's draft-test selects only need URL/key/network flags before
**Test connection** discovers folders and profiles; the generic card allows a
draft test to skip required option errors until the test discovers them.

## Metadata source (temporary exception)

Ampy3 has no backend settings-field registry: `GET /v1/settings/` returns one flat
`SettingsOut` document and each page picks its fields. Group titles, advanced
flags and conditional notes therefore live in the app-local map
`web/src/components/Settings/settingsGroups.ts`.

This is a **documented temporary exception** to ADR 0025 S2/S11, not the target
state. Revisit trigger: when the backend exposes additive group/advanced/
`visible_when` metadata, move the map to the API and delete the local one.
Until then the map carries a TODO and is covered by
`settingsGroups.test.ts`.

## Secrets

Settings secrets stay write-only and are drafted with the form: the OIDC client
secret keeps the stored value when blank, replaces it when non-empty, and clears
it with an explicit checkbox (sent as JSON `null`). The stored value is never
rendered, and only the configured/not-set flag is exposed. The secret key
rotation on Security is an explicit immediate action, separate from the draft,
and its dialog says so.

## Verification

Settings tests cover save/discard scope, the error summary and focus, group
expand/collapse and conditional/hash expansion, the mobile selector, the leave
guard and secret keep/replace/clear, plus axe assertions on the form pages.
