import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";
import { createHostViteConfig } from "./ui-components/tooling/host-vite.mjs";

const iconsDir = fileURLToPath(new URL("./icons", import.meta.url));
const publicDir = fileURLToPath(new URL("./public", import.meta.url));

/**
 * Shared icons, the pre-paint theme script and peer dedupe come from the
 * ui-components factory (consumed by relative submodule path; its
 * uiSource/nodeModulesDir defaults resolve to the same paths this config
 * previously computed by hand).
 *
 * Ampy3 special cases are factory parameters, not forks:
 * - env proxy: the factory reads no env, so this config resolves
 *   loadEnv(mode, process.cwd(), "").VITE_PROXY_TARGET (falling back to
 *   http://localhost:8000) and passes proxyTarget (single /api,
 *   changeOrigin: true) exactly as before.
 * - theme.js: theme.fileName "theme.js" keeps the existing
 *   <script src="/theme.js"> tag/URL unchanged; the plugin detects the
 *   tag, emits dist/theme.js and serves it in dev. The script stays an
 *   external classic script, no inline script, so the CSP rationale in
 *   the old hand-copied public/theme.js header holds.
 * - publicDir: a string goes to the shared-icons plugin only; the factory
 *   leaves top-level publicDir unset, i.e. Vite's default "public"
 *   directory (build-diff proven at adoption).
 * - plugin order tailwindcss before react is Ampy3's existing host order,
 *   preserved via plugins; react() and tailwindcss() return plugin
 *   arrays, hence the spreads (Vite flattens plugin arrays itself).
 * - the regex @ui alias (this repo's existing form) is aliasStyle:
 *   "regex". No base is passed (Vite default /), as before.
 */
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return createHostViteConfig({
    iconsDir,
    publicDir,
    theme: { storageKey: "ui-components:theme", fileName: "theme.js" },
    proxyTarget: env.VITE_PROXY_TARGET || "http://localhost:8000",
    server: { port: 5173 },
    plugins: [...tailwindcss(), ...react()],
    aliasStyle: "regex",
  });
});
