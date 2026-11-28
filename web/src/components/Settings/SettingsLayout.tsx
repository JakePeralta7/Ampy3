import { PageLayout } from "@ui";
import { Settings as SettingsIcon } from "lucide-react";
import { Outlet } from "react-router-dom";

export function SettingsLayout() {
  return (
    <PageLayout title="Settings" icon={<SettingsIcon size={28} className="text-fg-muted" />}>
      <Outlet />
    </PageLayout>
  );
}
