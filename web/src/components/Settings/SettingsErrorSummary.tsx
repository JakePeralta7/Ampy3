import { ErrorSummary, type ErrorSummaryProps } from "@ui";
import type { MouseEvent } from "react";
import { flushSync } from "react-dom";

/** Field id from a summary anchor (`href="#field-id"`), if the click was one. */
function anchorFieldId(target: EventTarget | null): string | null {
  if (!(target instanceof Element)) return null;
  const anchor = target.closest("a[href^='#']");
  const href = anchor?.getAttribute("href");
  if (!href || href === "#") return null;
  return decodeURIComponent(href.slice(1));
}

/**
 * `ErrorSummary` for Settings pages: activating an item also expands every
 * collapsed `SettingsGroup` that hides the target field.
 *
 * `SettingsGroup` deliberately lets a manual toggle win over `forceOpen`
 * (the shared policy), so an error alone cannot re-open a group the user
 * collapsed. An explicit summary click must win: this capture handler clicks
 * the group's disclosure synchronously (before `ErrorSummary` focuses the
 * field), so the field is visible and focusable when the focus runs. Nested
 * groups are expanded from the inside out.
 */
export function SettingsErrorSummary(props: ErrorSummaryProps) {
  const handleClickCapture = (event: MouseEvent<HTMLDivElement>) => {
    const fieldId = anchorFieldId(event.target);
    if (!fieldId) return;
    let node: Element | null = document.getElementById(fieldId);
    while (node) {
      const panel = node.closest<HTMLElement>('[id$="-panel"][hidden]');
      if (!panel) break;
      const toggle = document.getElementById(panel.id.replace(/-panel$/, "-toggle"));
      if (!(toggle instanceof HTMLElement)) break;
      flushSync(() => toggle.click());
      node = panel.parentElement;
    }
  };

  return (
    <div onClickCapture={handleClickCapture}>
      <ErrorSummary {...props} />
    </div>
  );
}
