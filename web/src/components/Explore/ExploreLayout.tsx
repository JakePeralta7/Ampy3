import { PageLayout } from "@ui";
import { Compass } from "lucide-react";
import { Outlet } from "react-router-dom";

export function ExploreLayout() {
  return (
    <PageLayout title="Explore" icon={<Compass size={28} className="text-fg-muted" />}>
      <Outlet />
    </PageLayout>
  );
}
