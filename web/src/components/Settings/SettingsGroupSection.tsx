import { SettingsGroup } from "@ui";
import type { ReactNode } from "react";
import {
  type SettingsGroupMeta,
  type SettingsGroupStateInput,
  settingsGroupState,
} from "./settingsGroups";

interface SettingsGroupSectionProps {
  group: SettingsGroupMeta;
  stateInput?: SettingsGroupStateInput;
  badges?: ReactNode;
  /** Heading level for the group title; defaults to 2 (page h1, group h2). */
  headingLevel?: 2 | 3 | 4;
  children: ReactNode;
}

/**
 * One Settings group as an accessible disclosure. Advanced groups start
 * collapsed ("Advanced: ..."), conditional groups start collapsed until their
 * condition is active, and unsaved/error/restart/hash state requests expansion
 * while a manual choice stays remembered (SettingsGroup's manual-first policy).
 */
export function SettingsGroupSection({
  group,
  stateInput,
  badges,
  headingLevel = 2,
  children,
}: SettingsGroupSectionProps) {
  const state = settingsGroupState(group, stateInput);
  return (
    <SettingsGroup
      id={group.id}
      title={group.advanced ? `Advanced: ${group.title}` : group.title}
      description={
        group.condition ? (
          <>
            {group.description} <span className="text-fg-muted">{group.condition.note}.</span>
          </>
        ) : (
          group.description
        )
      }
      summary={state.summary}
      badges={badges}
      headingLevel={headingLevel}
      defaultOpen={!group.advanced && !group.condition}
      forceOpen={state.forceOpen}
    >
      {children}
    </SettingsGroup>
  );
}
