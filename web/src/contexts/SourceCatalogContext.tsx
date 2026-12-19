/**
 * Source registry catalog for the whole authenticated app.
 *
 * The provider wraps the routed pages once (Ampy3AppLayout) and owns the
 * single GET /v1/sources/ query; consumers read the value through
 * useSourceCatalog, so a catalog arrival re-renders every label instead of
 * relying on a module cache nothing subscribes to.
 */

import { createContext, type ReactNode, useContext } from "react";
import { useSourceCatalog as useSourceCatalogQuery } from "../hooks/useSourceCatalog";
import type { SourceInfoLike } from "../lib/presentation";

const SourceCatalogContext = createContext<readonly SourceInfoLike[]>([]);

/** Whether the catalog query may run for this route/auth state. */
export function shouldLoadSourceCatalog({
  pathname,
  user,
  loading,
}: {
  pathname: string;
  user: unknown;
  loading: boolean;
}): boolean {
  const isPublicRoute = pathname.startsWith("/login") || pathname.startsWith("/setup");
  return !isPublicRoute && !loading && Boolean(user);
}

export function SourceCatalogProvider({
  enabled = true,
  children,
}: {
  enabled?: boolean;
  children: ReactNode;
}) {
  const { data } = useSourceCatalogQuery(enabled);
  return (
    <SourceCatalogContext.Provider value={data ?? []}>{children}</SourceCatalogContext.Provider>
  );
}

/** The /sources catalog, or an empty list until it loads. */
export function useSourceCatalog(): readonly SourceInfoLike[] {
  return useContext(SourceCatalogContext);
}
