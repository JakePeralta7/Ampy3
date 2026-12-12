import { readdirSync, readFileSync } from "node:fs";
import { basename, join } from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type Plugin } from "vite";

const uiSource = fileURLToPath(new URL("./ui-components/src", import.meta.url));
const iconsDir = fileURLToPath(new URL("./icons", import.meta.url));

/**
 * Serves and emits only the SVGs from the shared icons submodule. The
 * built-in `publicDir` is therefore pointed at our own `public/` folder
 * (which contains only theme.js, the pre-paint theme script) instead of
 * the default: copying the submodule root would drag its `.git`
 * directory and docs into `dist`, which is both slow and unsafe on Windows.
 */
function sharedIcons(dir: string): Plugin {
  const svgFiles = () => readdirSync(dir).filter((file) => file.endsWith(".svg"));

  return {
    name: "shared-icons",
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (!req.url) return next();
        let pathname: string;
        try {
          pathname = decodeURIComponent(req.url.split("?")[0]);
        } catch {
          return next();
        }
        if (!pathname.startsWith("/") || !pathname.endsWith(".svg")) return next();
        const name = pathname.slice(1);
        if (name !== basename(name)) return next();
        try {
          const svg = readFileSync(join(dir, name));
          res.setHeader("Content-Type", "image/svg+xml");
          res.end(svg);
        } catch {
          next();
        }
      });
    },
    generateBundle() {
      for (const file of svgFiles()) {
        this.emitFile({ type: "asset", fileName: file, source: readFileSync(join(dir, file)) });
      }
    },
  };
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  return {
    plugins: [sharedIcons(iconsDir), tailwindcss(), react()],
    publicDir: "public",
    resolve: {
      alias: [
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
