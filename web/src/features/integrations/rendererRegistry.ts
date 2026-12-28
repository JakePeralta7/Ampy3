/**
 * Typed integration renderer registry.
 *
 * Integration ids are open strings from the backend catalog, so the registry
 * only maps ids to custom presentation components. Unknown ids return
 * `undefined` and the settings page falls back to the metadata-driven
 * `GenericConnectionCard` instead of failing. Entries are fixed at creation
 * (composition root); the facade and id list are frozen and read-only.
 */
import type { ComponentType } from "react";
import type { IntegrationConnection, IntegrationOut } from "../../api/integrations";
import { ConnectionCard as DispatchConnectionCard } from "./dispatch/ConnectionCard";
import { ConnectionCard as LidarrConnectionCard } from "./lidarr/ConnectionCard";

export interface IntegrationRendererProps {
  integration: IntegrationOut;
  connection: IntegrationConnection;
  onReload?: () => Promise<unknown>;
}

export type IntegrationRenderer = ComponentType<IntegrationRendererProps>;

export interface IntegrationRendererRegistry {
  get(integrationId: string): IntegrationRenderer | undefined;
  has(integrationId: string): boolean;
  ids(): readonly string[];
}

export function createIntegrationRendererRegistry(
  initialEntries: ReadonlyArray<readonly [string, IntegrationRenderer]> = [],
): IntegrationRendererRegistry {
  const renderers = new Map<string, IntegrationRenderer>();

  const add = (integrationId: string, renderer: IntegrationRenderer): void => {
    const id = integrationId.trim();
    if (!id) throw new Error("Integration renderer id must not be empty");
    if (renderers.has(id)) {
      throw new Error(`Integration renderer already registered for "${id}"`);
    }
    renderers.set(id, renderer);
  };

  for (const [id, renderer] of initialEntries) add(id, renderer);

  // The Map is private to this closure; lookups normalize ids the same way
  // registration does, and ids() exposes a fresh frozen snapshot.
  const registry: IntegrationRendererRegistry = {
    get: (integrationId) => renderers.get(integrationId.trim()),
    has: (integrationId) => renderers.has(integrationId.trim()),
    ids: () => Object.freeze([...renderers.keys()]),
  };

  return Object.freeze(registry);
}

// Composition root for the app shell: custom integration renderers are wired
// here (never by editing ConnectionsSettings), and the metadata-driven generic
// card is the page-level fallback for every id without an entry.
export const integrationRendererRegistry = createIntegrationRendererRegistry([
  ["dispatch", DispatchConnectionCard],
  ["lidarr", LidarrConnectionCard],
]);

export function getIntegrationRenderer(integrationId: string): IntegrationRenderer | undefined {
  return integrationRendererRegistry.get(integrationId);
}
