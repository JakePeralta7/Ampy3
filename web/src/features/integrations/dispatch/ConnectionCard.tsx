/**
 * Dispatch's registered integration renderer: the shared metadata-driven
 * connection card with Dispatch-specific copy, project/resolve-status test
 * details and the managed-tasks footer.
 */

import { type ConnectionCardCopy, GenericConnectionCard } from "../GenericConnectionCard";
import type { IntegrationRendererProps } from "../rendererRegistry";
import { DISPATCH_CONNECTION_MESSAGES, dispatchConnectionNextStep } from "./connectionPresentation";
import { ManagedTasksSection } from "./ManagedTasksSection";

const DISPATCH_CONNECTION_COPY: ConnectionCardCopy = {
  changeTitle: (integrationName) => `Change ${integrationName} project?`,
  changeMessage: (integrationName) =>
    `Changing the project abandons the managed tasks and local pointers recorded for the previous project. ${integrationName} tasks themselves are not deleted.`,
  changeConfirmLabel: "Change project and save",
  disconnectTitle: (targetName) => `Disconnect ${targetName}?`,
  disconnectMessage: (integrationName) =>
    `Disconnecting clears the stored secret, disables the ${integrationName} connection, and abandons local managed-task pointers. ${integrationName} tasks themselves are not deleted.`,
};

export function ConnectionCard(props: IntegrationRendererProps) {
  return (
    <GenericConnectionCard
      {...props}
      nextStep={dispatchConnectionNextStep}
      messages={DISPATCH_CONNECTION_MESSAGES}
      showProjectMetadata
      copy={DISPATCH_CONNECTION_COPY}
      renderDetails={({ integration, connection, statusOptions, hasCapability }) =>
        hasCapability("track_tasks") ? (
          <div className="border-t border-border pt-4">
            <ManagedTasksSection
              integrationId={integration.id}
              targetId={connection.target_id}
              targetName={connection.target_name}
              configured={connection.configured}
              statuses={statusOptions}
            />
          </div>
        ) : null
      }
    />
  );
}
