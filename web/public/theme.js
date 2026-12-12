// Sets the initial theme class before first paint to avoid a flash of
// the wrong theme. External same-origin file (served from public/) so
// no inline <script> is needed in index.html -- a prerequisite for
// enforcing Content-Security-Policy without an 'unsafe-inline' carve-out.
(() => {
  try {
    const k = "ui-components:theme";
    const s = localStorage.getItem(k);
    const m = s === "light" || s === "dark" || s === "system" ? s : "system";
    const d =
      m === "dark" || (m === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
    document.documentElement.classList.toggle("dark", d);
  } catch (_e) {
    document.documentElement.classList.toggle("dark", false);
  }
})();
