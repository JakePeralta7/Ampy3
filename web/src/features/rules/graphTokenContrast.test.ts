/// <reference types="node" />
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

/**
 * Contrast guardrail for the local graph categorical tokens.
 *
 * The --graph-node-* / --graph-port-* / --graph-canvas-edge* tokens are the
 * documented data-viz exception in globals.css. Two invariants must hold in
 * both modes, computed from the actual token values in the CSS files:
 *
 * - marks: every graph token meets >= 3:1 non-text contrast against both
 *   canvas surfaces (--bg-surface, --bg-inset);
 * - header text: every --graph-node-* category color (the BaseNode header
 *   background in NodeComponents.tsx) meets >= 4.5:1 against the header ink
 *   (--fg-on-accent, which resolves to --accent-fg).
 *
 * If a future token tweak breaks either invariant this test fails with the
 * offending pairs listed.
 */

type Mode = "light" | "dark";
type Hsl = [number, number, number];

function readCss(relativeUrl: string): string {
  return readFileSync(fileURLToPath(new URL(relativeUrl, import.meta.url)), "utf8");
}

/** Parse declarations from the flat :root/.light and .dark blocks. */
function parseTokenBlocks(css: string): Record<Mode, Map<string, string>> {
  const withoutComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const modes: Record<Mode, Map<string, string>> = { light: new Map(), dark: new Map() };
  for (const match of withoutComments.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selector = match[1];
    const body = match[2];
    const mode: Mode | null = selector.includes(".dark")
      ? "dark"
      : selector.includes(":root") || selector.includes(".light")
        ? "light"
        : null;
    if (!mode) continue;
    for (const decl of body.matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
      modes[mode].set(decl[1], decl[2].trim());
    }
  }
  return modes;
}

function parseHsl(value: string): Hsl | null {
  const match = value.match(/(-?[\d.]+)\s+([\d.]+)%\s+([\d.]+)%/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

function hslToRgb([h, s, l]: Hsl): [number, number, number] {
  const sat = s / 100;
  const light = l / 100;
  const c = (1 - Math.abs(2 * light - 1)) * sat;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = light - c / 2;
  let rgb: [number, number, number];
  const seg = h / 60;
  if (seg < 1) rgb = [c, x, 0];
  else if (seg < 2) rgb = [x, c, 0];
  else if (seg < 3) rgb = [0, c, x];
  else if (seg < 4) rgb = [0, x, c];
  else if (seg < 5) rgb = [x, 0, c];
  else rgb = [c, 0, x];
  return [
    Math.round((rgb[0] + m) * 255),
    Math.round((rgb[1] + m) * 255),
    Math.round((rgb[2] + m) * 255),
  ];
}

function luminance([r, g, b]: [number, number, number]): number {
  const channel = (v: number) => {
    const f = v / 255;
    return f <= 0.03928 ? f / 12.92 : ((f + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

function contrastRatio(a: Hsl, b: Hsl): number {
  const la = luminance(hslToRgb(a));
  const lb = luminance(hslToRgb(b));
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

const graphTokens = parseTokenBlocks(readCss("../../globals.css"));
const accentTokens = parseTokenBlocks(readCss("../../accent.css"));
const sharedTokens = parseTokenBlocks(
  readCss("../../../node_modules/@jakeperalta7/ui-components/src/styles/tokens.css"),
);

/** Resolve a token declared as a var() reference to another token (one level). */
function resolveToken(mode: Mode, name: string): string {
  const merged = new Map([...accentTokens[mode], ...sharedTokens[mode], ...graphTokens[mode]]);
  const value = merged.get(name);
  if (value === undefined) throw new Error(`token ${name} not found for ${mode} mode`);
  const alias = value.match(/^var\((--[\w-]+)\)$/);
  if (alias) {
    const target = merged.get(alias[1]);
    if (target === undefined) throw new Error(`token ${alias[1]} (via ${name}) not found`);
    return target;
  }
  return value;
}

function hslOf(mode: Mode, name: string): Hsl {
  const raw = resolveToken(mode, name);
  const parsed = parseHsl(raw);
  if (!parsed) throw new Error(`token ${name} is not an HSL triplet: ${raw}`);
  return parsed;
}

const CATEGORIES = [
  "--graph-node-input",
  "--graph-node-string",
  "--graph-node-logic",
  "--graph-node-plex",
  "--graph-node-compare",
  "--graph-node-default",
] as const;

const MODES: Mode[] = ["light", "dark"];

describe("graph token contrast", () => {
  it("defines every category and canvas token in both modes", () => {
    for (const mode of MODES) {
      for (const token of [...CATEGORIES, "--graph-canvas-edge", "--graph-canvas-edge-muted"]) {
        expect(graphTokens[mode].has(token), `${token} missing in ${mode} globals`).toBe(true);
      }
      const ports = [...graphTokens[mode].keys()].filter((name) =>
        name.startsWith("--graph-port-"),
      );
      expect(ports.length).toBeGreaterThan(0);
    }
  });

  it("keeps every category header text pair at >= 4.5:1 in both modes", () => {
    const failures: string[] = [];
    for (const mode of MODES) {
      const ink = hslOf(mode, "--fg-on-accent");
      for (const token of CATEGORIES) {
        const ratio = contrastRatio(ink, hslOf(mode, token));
        if (ratio < 4.5) failures.push(`${mode} ${token} header text: ${ratio.toFixed(2)}:1`);
      }
    }
    expect(failures).toEqual([]);
  });

  it("keeps every graph mark at >= 3:1 against both canvas surfaces in both modes", () => {
    const failures: string[] = [];
    for (const mode of MODES) {
      const surfaces: Array<[string, Hsl]> = [
        ["--bg-surface", hslOf(mode, "--bg-surface")],
        ["--bg-inset", hslOf(mode, "--bg-inset")],
      ];
      const marks = [...graphTokens[mode].keys()].filter((name) => name.startsWith("--graph-"));
      expect(marks.length).toBeGreaterThan(0);
      for (const token of marks) {
        const color = hslOf(mode, token);
        for (const [surfaceName, surface] of surfaces) {
          const ratio = contrastRatio(surface, color);
          if (ratio < 3) failures.push(`${mode} ${token} vs ${surfaceName}: ${ratio.toFixed(2)}:1`);
        }
      }
    }
    expect(failures).toEqual([]);
  });
});
