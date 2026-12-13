import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";
import { dedupeResolveConfig } from "./ui-components/tooling/dedupe.mjs";
import { sharedIconsPlugin } from "./ui-components/tooling/shared-icons.mjs";
import { themeInitPlugin } from "./ui-components/tooling/theme-init.mjs";

const uiSource = fileURLToPath(new URL("./ui-components/src", import.meta.url));
const iconsDir = fileURLToPath(new URL("./icons", import.meta.url));
const publicDir = fileURLToPath(new URL("./public", import.meta.url));
const peerResolve = dedupeResolveConfig(fileURLToPath(new URL("./node_modules", import.meta.url)));

/**
 * Shared icons, the pre-paint theme script and peer dedupe come from the
 * ui-components tooling (consumed by relative submodule path).
 *
 * themeInitPlugin uses fileName "theme.js" so the existing
 * <script src="/theme.js"> tag in index.html (and its URL) is unchanged:
 * the plugin detects the tag, emits dist/theme.js and serves it in dev.
 * The script stays an external classic script — no inline script — so
 * the CSP rationale in the old hand-copied public/theme.js header holds.
 */
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return {
    plugins: [
      sharedIconsPlugin({ iconsDir, publicDir }),
      themeInitPlugin({ storageKey: "ui-components:theme", fileName: "theme.js" }),
      tailwindcss(),
      react(),
    ],
    publicDir: "public",
    resolve: {
      dedupe: peerResolve.dedupe,
      // Merge peer-dedupe aliases with the host @ui alias. The regex form
      // is Ampy3's existing alias; the production build (which resolves
      // every @ui subpath import) is the proof the merge is safe.
      alias: [
        ...peerResolve.alias,
        { find: /^@ui$/, replacement: `${uiSource}/index.ts` },
        { find: /^@ui\//, replacement: `${uiSource}/` },
      ],
    },
    server: {
      port: 5173,
      proxy: {
        "/api": {
          target: env.VITE_PROXY_TARGET || "http://localhost:8000",
          changeOrigin: true,
        },
      },
    },
  };
});
