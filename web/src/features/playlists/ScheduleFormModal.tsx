import { Modal } from "@ui";
import type { CreateScheduledSyncInput, ScheduledSync } from "../../api/schedules";
import { ScheduleForm, type ScheduleFormPrefill } from "./ScheduleForm";

interface ScheduleFormModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateScheduledSyncInput) => Promise<boolean>;
  editingSync?: ScheduledSync | null;
  prefill?: ScheduleFormPrefill;
  isLoading?: boolean;
  error?: string | null;
}

export function ScheduleFormModal({
  isOpen,
  onClose,
  onSubmit,
  editingSync,
  prefill,
  isLoading,
  error,
}: ScheduleFormModalProps) {
  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title={
        editingSync ? "Edit Schedule" : prefill ? "Create Sync from Explore" : "Add New Schedule"
      }
      size="sm"
    >
      <ScheduleForm
        onSubmit={async (input) => {
          const success = await onSubmit(input);
          if (success) onClose();
          return success;
        }}
        editingSync={editingSync}
        prefill={prefill}
        onCancel={onClose}
        isLoading={isLoading}
        error={error}
      />
    </Modal>
  );
}
