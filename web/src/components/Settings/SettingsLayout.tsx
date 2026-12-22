import { SettingsNavSelect } from "@ui";
import { Outlet, useLocation, useNavigate } from "react-router-dom";
import { SettingsDraftGuardProvider } from "./SettingsDraftGuard";
import { SETTINGS_SECTIONS, settingsSectionForPath } from "./settingsSections";

/**
 * Settings route layout: the mobile section selector (the desktop sidebar is
 * the primary navigation, ADR 0025 S1) and the shared leave guard for drafts.
 */
export function SettingsLayout() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const section = settingsSectionForPath(pathname);

  return (
    <SettingsDraftGuardProvider>
      <div className="border-b border-border bg-bg-surface md:hidden">
        <div className="mx-auto w-full max-w-3xl px-6 py-3">
          <SettingsNavSelect
            options={SETTINGS_SECTIONS.map(({ path, label }) => ({ value: path, label }))}
            value={section?.path ?? SETTINGS_SECTIONS[0].path}
            onChange={(value) => navigate(value)}
          />
        </div>
      </div>
      <Outlet />
    </SettingsDraftGuardProvider>
  );
}
