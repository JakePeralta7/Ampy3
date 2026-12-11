import ReactDOM from "react-dom/client";
import { RouterProvider } from "react-router-dom";
import "./globals.css";
import { createAppBrowserRouter } from "./router";

const root = ReactDOM.createRoot(document.getElementById("root") as HTMLElement);
// Data router (see router.tsx): required for useBlocker-based dirty guards.
// The layout route element installs the @ui router adapter + auth providers.
root.render(<RouterProvider router={createAppBrowserRouter()} />);
