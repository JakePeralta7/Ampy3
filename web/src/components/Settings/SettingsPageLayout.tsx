import { PageLayout, type PageLayoutProps } from "@ui";
import { ChevronRight } from "lucide-react";
import { Link, useInRouterContext } from "react-router-dom";

interface SettingsPageLayoutProps extends PageLayoutProps {
  /** Leaf breadcrumb label; defaults to the page title. */
  breadcrumbLabel?: string;
}

/**
 * Settings breadcrumb trail. Ampy3 is a react-router app and the shared UI
 * router adapter is not wired in its runtime, so this uses react-router's Link
 * directly to keep SPA navigation. It renders only inside a router (never in
 * bare component tests, which render pages without one).
 */
function SettingsBreadcrumbs({ page }: { page: string }) {
  const inRouter = useInRouterContext();
  if (!inRouter) return null;
  return (
    <nav aria-label="Breadcrumb" className="flex flex-wrap items-center gap-1 text-small">
      <Link to="/settings" className="focus-ring rounded-sm text-fg-muted hover:text-fg">
        Settings
      </Link>
      <ChevronRight aria-hidden className="mx-1 h-3.5 w-3.5 text-fg-subtle" />
      <span aria-current="page" className="text-fg-muted">
        {page}
      </span>
    </nav>
  );
}

/** PageLayout for Settings destinations: the same shell plus the breadcrumb trail. */
export function SettingsPageLayout({ breadcrumbLabel, ...props }: SettingsPageLayoutProps) {
  return (
    <PageLayout
      {...props}
      breadcrumbs={<SettingsBreadcrumbs page={breadcrumbLabel ?? props.title} />}
    />
  );
}
