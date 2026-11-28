import { ReactRouterUiProvider } from "@ui/adapters/react-router";
import ReactDOM from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { Ampy3AppLayout } from "./components/layout/Ampy3AppLayout";
import { AuthProvider } from "./contexts/AuthContext";
import "./globals.css";

const root = ReactDOM.createRoot(document.getElementById("root") as HTMLElement);
root.render(
  <BrowserRouter>
    <ReactRouterUiProvider>
      <AuthProvider>
        <Ampy3AppLayout />
      </AuthProvider>
    </ReactRouterUiProvider>
  </BrowserRouter>,
);
