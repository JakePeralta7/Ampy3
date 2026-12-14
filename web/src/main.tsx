import ReactDOM from "react-dom/client";

import App from "./App";
import "./globals.css";

const root = ReactDOM.createRoot(document.getElementById("root") as HTMLElement);
// Data router (see router.tsx): required for useBlocker-based dirty guards.
// The outermost ErrorBoundary lives in App.tsx (the Dispatch/Gateway shape)
// so it can be render-tested; the pathname-keyed boundary is RouteBoundary
// in Ampy3AppLayout (the per-route boundary catches page errors and offers
// reload/home recovery there).
root.render(<App />);
