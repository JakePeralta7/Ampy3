import { useEffect, useState } from "react";

function readHash(): string {
  return typeof window === "undefined" ? "" : window.location.hash.replace(/^#/, "");
}

/** Current `location.hash` target without the leading '#', kept in sync. */
export function useHashTarget(): string | null {
  const [hash, setHash] = useState(readHash);

  useEffect(() => {
    const onChange = () => setHash(readHash());
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);

  useEffect(() => {
    if (!hash) return;
    const target = document.getElementById(hash);
    if (target && typeof target.scrollIntoView === "function") {
      target.scrollIntoView({ block: "start" });
    }
  }, [hash]);

  return hash || null;
}
