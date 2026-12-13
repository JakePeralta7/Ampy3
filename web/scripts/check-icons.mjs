#!/usr/bin/env node
/**
 * Verifies that Ampy3's icon URLs resolve to files in the shared `web/icons`
 * submodule, and that no local SVG assets are reintroduced into the app.
 */
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";

const root = new URL("..", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const iconsDir = join(root, "icons");
const srcDir = join(root, "src");
const publicDir = join(root, "public");

const errors = [];
const registrySource = readFileSync(join(srcDir, "lib", "icons.ts"), "utf8");
const entries = [...registrySource.matchAll(/\w+:\s*"(\/[^"]+\.svg)"/g)].map((match) => match[1]);

if (!entries.length) errors.push("no icon URLs found in src/lib/icons.ts");

for (const url of entries) {
  const file = join(iconsDir, url.slice(1));
  if (!existsSync(file)) errors.push(`missing shared icon: ${url}`);
}

function walk(dir) {
  if (!existsSync(dir)) return;
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry);
    if (statSync(path).isDirectory()) walk(path);
    else if (path.endsWith(".svg"))
      errors.push(`local SVG asset is not allowed: ${path.slice(root.length)}`);
  }
}

walk(srcDir);
walk(publicDir);

// public/ holds no runtime assets: the pre-paint theme script is now
// emitted/served by themeInitPlugin (see vite.config.ts) as an external
// same-origin file, so index.html needs no inline <script> under a
// Content-Security-Policy. Only the .gitkeep placeholder may sit there;
// anything else is an asset trying to bypass the icons submodule (or the
// bundle) and is rejected. SVGs are additionally rejected anywhere under
// src/ or public/ by the walk above.
const allowedPublicFiles = new Set([".gitkeep"]);
if (existsSync(publicDir)) {
  for (const entry of readdirSync(publicDir)) {
    if (!allowedPublicFiles.has(entry))
      errors.push(
        `unexpected file in web/public: ${entry}; only .gitkeep is allowed there (SVGs belong in the icons submodule)`,
      );
  }
}

if (errors.length) {
  console.error("Icon check failed:");
  for (const error of errors) console.error(`  - ${error}`);
  process.exit(1);
}

console.log(`Icon check passed (${entries.length} shared icons).`);
