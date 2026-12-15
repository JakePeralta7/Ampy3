#!/usr/bin/env node
/**
 * Fails when the entry (main) chunk grows past its budget, so route
 * code-splitting cannot silently regress. Run `pnpm build` first, then
 * `pnpm check:bundle`. The budget is the measured post-split main chunk
 * (689.82 kB, 2026-12-15) plus ~15% headroom (689.82 * 1.15 = 793.29,
 * rounded up to the nearest 5 kB per the Gateway convention = 795 kB);
 * override with MAIN_CHUNK_BUDGET_KB when deliberately re-baselining.
 */
import { existsSync, readFileSync, statSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const webRoot = dirname(dirname(fileURLToPath(import.meta.url)));
const distDir = join(webRoot, "dist");
const indexHtml = join(distDir, "index.html");
const budgetRaw = process.env.MAIN_CHUNK_BUDGET_KB;
const budgetKb = budgetRaw ? Number(budgetRaw) : 795;
if (!Number.isFinite(budgetKb) || budgetKb <= 0) {
  console.error(
    `Bundle check failed: MAIN_CHUNK_BUDGET_KB must be a positive number, got ${JSON.stringify(budgetRaw)}.`,
  );
  process.exit(1);
}

if (!existsSync(indexHtml)) {
  console.error("Bundle check failed: dist/index.html not found. Run `pnpm build` first.");
  process.exit(1);
}

const html = readFileSync(indexHtml, "utf8");
const scriptTags = html.match(/<script[^>]*>/g) ?? [];
const entryTag = scriptTags.find((tag) => tag.includes('type="module"') && tag.includes(".js"));
const src = entryTag?.match(/src="([^"]+)"/)?.[1];

if (!src) {
  console.error("Bundle check failed: no module entry script found in dist/index.html.");
  process.exit(1);
}

// Ampy3 builds with base "/" (vite.config.ts passes no base to
// createHostViteConfig, i.e. the Vite default), so the entry src is
// "/assets/..." while the file on disk is dist/assets/...; strip only
// the leading slash (Gateway form; Plogger additionally strips its
// "/ui/" base prefix).
const entryPath = join(distDir, src.replace(/^\//, ""));
if (!existsSync(entryPath)) {
  console.error(`Bundle check failed: entry chunk ${src} does not exist on disk.`);
  process.exit(1);
}

const sizeKb = statSync(entryPath).size / 1000;
console.log(`Main chunk ${src}: ${sizeKb.toFixed(2)} kB (budget ${budgetKb} kB).`);
if (sizeKb > budgetKb) {
  console.error(
    `Bundle check failed: main chunk ${sizeKb.toFixed(2)} kB exceeds budget ${budgetKb} kB. ` +
      "Code-split heavy routes (see the React.lazy RuleProgram seam in src/router.tsx) or re-baseline deliberately.",
  );
  process.exit(1);
}
