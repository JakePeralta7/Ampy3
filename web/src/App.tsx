import { ErrorBoundary } from "@ui";
import { RouterProvider } from "react-router-dom";

import { createAppBrowserRouter } from "./router";

let router: ReturnType<typeof createAppBrowserRouter> | undefined;

function RoutedApp() {
  // Created lazily once, inside the boundary: a data-router construction
  // failure lands in the root fallback instead of a blank screen (and
  // module eval never touches the router, so this stays render-testable).
  router ??= createAppBrowserRouter();
  return <RouterProvider router={router} />;
}

/**
 * Outermost boundary: catches render errors anywhere in the routed tree
 * (layout/providers, guards, pages) instead of a blank screen.
 * Reset-on-navigation is handled app-side by the pathname-keyed
 * RouteBoundary in Ampy3AppLayout, which lives inside the router.
 */
export default function App() {
  return (
    <ErrorBoundary>
      <RoutedApp />
    </ErrorBoundary>
  );
}
