/**
 * Typed integration renderer registry.
 *
 * Integration ids are open strings from the backend catalog, so the registry
 * only maps ids to custom presentation components. Unknown ids return
 * `undefined` and the settings page falls back to the metadata-driven
 * `GenericConnectionCard` instead of failing.
 */
import type { ComponentType } from "react";
import type { IntegrationConnection, IntegrationOut } from "../../api/integrations";
import { ConnectionCard as DispatchConnectionCard } from "./dispatch/ConnectionCard";

export interface IntegrationRendererProps {
  integration: IntegrationOut;
  connection: IntegrationConnection;
  onReload?: () => Promise<unknown>;
}

export type IntegrationRenderer = ComponentType<IntegrationRendererProps>;

export interface IntegrationRendererLookup {
  get(integrationId: string): IntegrationRenderer | undefined;
  has(integrationId: string): boolean;
  ids(): readonly string[];
}

export interface IntegrationRendererRegistry extends IntegrationRendererLookup {
  /** Register a renderer id; returns a disposer that removes only this entry. */
  register(integrationId: string, renderer: IntegrationRenderer): () => void;
}

export function createIntegrationRendererRegistry(
  initialEntries: ReadonlyArray<readonly [string, IntegrationRenderer]> = [],
): IntegrationRendererRegistry {
  const renderers = new Map<string, IntegrationRenderer>();

  const register = (integrationId: string, renderer: IntegrationRenderer): (() => void) => {
    const id = integrationId.trim();
    if (!id) throw new Error("Integration renderer id must not be empty");
    if (renderers.has(id)) {
      throw new Error(`Integration renderer already registered for "${id}"`);
    }
    renderers.set(id, renderer);
    return () => {
      if (renderers.get(id) === renderer) renderers.delete(id);
    };
  };

  const registry: IntegrationRendererRegistry = {
    get: (integrationId) => renderers.get(integrationId),
    has: (integrationId) => renderers.has(integrationId),
    ids: () => Object.freeze([...renderers.keys()]),
    register,
  };

  for (const [id, renderer] of initialEntries) register(id, renderer);

  // The facade is frozen; the backing Map stays private to this closure.
  return Object.freeze(registry);
}

// One app-level composition root: custom renderers are registered here (not
// by editing ConnectionsSettings), and the metadata-driven generic card is the
// page-level fallback for every id without an entry.
export const integrationRendererRegistry = createIntegrationRendererRegistry([
  ["dispatch", DispatchConnectionCard],
]);

export function getIntegrationRenderer(integrationId: string): IntegrationRenderer | undefined {
  return integrationRendererRegistry.get(integrationId);
}

export function registerIntegrationRenderer(
  integrationId: string,
  renderer: IntegrationRenderer,
): () => void {
  return integrationRendererRegistry.register(integrationId, renderer);
}
