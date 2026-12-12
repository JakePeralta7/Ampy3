import { ErrorBoundary } from "@ui";
import ReactDOM from "react-dom/client";
import { RouterProvider } from "react-router-dom";
import "./globals.css";
import { createAppBrowserRouter } from "./router";

const root = ReactDOM.createRoot(document.getElementById("root") as HTMLElement);
// Data router (see router.tsx): required for useBlocker-based dirty guards.
// The layout route element installs the @ui router adapter + auth providers.
// The outer ErrorBoundary catches render errors in the root layout/providers
// themselves (the per-route boundary in Ampy3AppLayout catches page errors
// and offers reload/home recovery there).
root.render(
  <ErrorBoundary>
    <RouterProvider router={createAppBrowserRouter()} />
  </ErrorBoundary>,
);
