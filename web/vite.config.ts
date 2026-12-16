import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";
// Imported by path into node_modules rather than the bare package specifier
// (@jakeperalta7/ui-components/tooling/host-vite.mjs): Vite's config bundler
// externalizes bare imports, and Node 26 refuses to strip TypeScript types
// for files under node_modules - the package's tooling/theme-init.mjs imports
// src/theme-init.ts. A relative specifier stays inside the config bundle, so
// Vite transforms that TS import normally.
import { createHostViteConfig } from "./node_modules/@jakeperalta7/ui-components/tooling/host-vite.mjs";

const iconsDir = fileURLToPath(new URL("./icons", import.meta.url));
const publicDir = fileURLToPath(new URL("./public", import.meta.url));
// The factory defaults nodeModulesDir relative to its own file, which is the
// host's node_modules only in the old submodule layout. The package now lives
// in node_modules, so the peer-dedupe aliases must point at the host's
// node_modules explicitly.
const nodeModulesDir = fileURLToPath(new URL("./node_modules", import.meta.url));

/**
 * Shared icons, the pre-paint theme script and peer dedupe come from the
 * ui-components factory (installed from the public npm registry as
 * @jakeperalta7/ui-components; its uiSource default resolves to the
 * package's own src).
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
    nodeModulesDir,
    theme: { storageKey: "ui-components:theme", fileName: "theme.js" },
    proxyTarget: env.VITE_PROXY_TARGET || "http://localhost:8000",
    server: { port: 5173 },
    plugins: [...tailwindcss(), ...react()],
    aliasStyle: "regex",
  });
});
