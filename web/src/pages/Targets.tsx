import { Button, Card, FormField, Skeleton, StatusBadge } from "@ui";
import { CheckCircle, Plug, Save, Server, XCircle } from "lucide-react";
import { useRegisterSettingsDraft } from "../components/Settings/SettingsDraftGuard";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import { useTargets } from "../hooks/useTargets";
import { ICONS } from "../lib/icons";

const ICONS_BY_ID = ICONS as Record<string, string>;

function TargetIcon({ targetId, size = 20 }: { targetId: string; size?: number }) {
  const src = ICONS_BY_ID[targetId.toLowerCase()];
  if (!src) {
    return <Server size={size} className="shrink-0" />;
  }
  return <img src={src} alt={targetId} width={size} height={size} className="shrink-0" />;
}

function TargetSection({
  title,
  icon,
  targetId,
  configured,
  fields,
  values,
  onFieldChange,
  onTest,
  onDiscard,
  onSubmit,
  testing,
  testingResult,
  saving,
  hasChanges,
}: {
  title: string;
  icon: React.ReactNode;
  targetId: string;
  configured: boolean;
  fields: {
    key: string;
    label: string;
    type?: "text" | "password";
    placeholder?: string;
    secretSet?: boolean;
  }[];
  values: Record<string, string>;
  onFieldChange: (key: string, val: string) => void;
  onTest: () => void;
  onDiscard: () => void;
  onSubmit: () => void;
  testing: boolean;
  testingResult: "pass" | "fail" | null;
  saving: boolean;
  hasChanges: boolean;
}) {
  const submitDisabled = testingResult !== "pass" || saving || !hasChanges;

  // Each card is its own save unit, so each registers its own draft: a typed
  // write-only secret or edited value is guarded on navigation and discardable
  // without touching the other targets.
  useRegisterSettingsDraft(`target-${targetId}`, `${title} settings`, hasChanges, onDiscard);

  return (
    <Card className="p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2 text-lg font-semibold text-fg">
          {icon}
          {title}
        </div>
        <StatusBadge
          status={configured ? "connected" : "unknown"}
          label={configured ? "Configured" : "Not configured"}
        />
      </div>

      {fields.map((field) => (
        <FormField
          key={field.key}
          id={`${targetId}-${field.key}`}
          label={field.label}
          type={field.type}
          value={values[field.key] ?? ""}
          onChange={(v) => onFieldChange(field.key, v)}
          placeholder={field.placeholder}
          secretSet={field.secretSet}
        />
      ))}

      <div className="flex items-center gap-3 pt-2">
        <Button variant="secondary" onClick={onTest} disabled={testing} icon={<Plug size={14} />}>
          {testing ? "Testing..." : "Test"}
        </Button>

        {testingResult === "pass" && (
          <span className="text-sm text-success-500 flex items-center gap-1">
            <CheckCircle size={14} /> Connection successful
          </span>
        )}
        {testingResult === "fail" && (
          <span className="text-sm text-danger-500 flex items-center gap-1">
            <XCircle size={14} /> Connection failed
          </span>
        )}

        <div className="flex-1" />

        <Button variant="secondary" onClick={onDiscard} disabled={!hasChanges || saving}>
          Discard
        </Button>
        <Button onClick={onSubmit} disabled={submitDisabled} icon={<Save size={14} />}>
          {saving ? "Saving..." : "Submit"}
        </Button>
      </div>
    </Card>
  );
}

export function TargetsPage() {
  const {
    targets,
    values,
    original,
    loading,
    saving,
    configuredById,
    testingById,
    testResultById,
    setField,
    discard,
    testConnection,
    save,
    error,
    refresh,
  } = useTargets();

  if (loading) {
    return (
      <div className="max-w-3xl p-8">
        <Skeleton />
      </div>
    );
  }

  return (
    <SettingsPageLayout
      title="Targets"
      subtitle="Configure media servers"
      icon={<Server size={28} className="text-fg-muted" />}
      maxWidth="md"
    >
      <div className="space-y-8">
        <ErrorBanner error={error} onRetry={() => void refresh()} />
        {(targets ?? []).map((target) => {
          const configured = Boolean(configuredById?.[target.id]);
          return (
            <TargetSection
              key={target.id}
              title={target.display_name || target.name || target.id}
              icon={<TargetIcon targetId={target.id} />}
              targetId={target.id}
              configured={configured}
              fields={target.config_fields.map((field) => ({
                key: field.key,
                label: field.label,
                type: field.type === "password" ? ("password" as const) : ("text" as const),
                placeholder: field.placeholder || undefined,
                secretSet: field.sensitive ? configured : undefined,
              }))}
              values={values}
              onFieldChange={setField}
              onTest={() => testConnection(target.id)}
              onDiscard={() => discard(target.id)}
              onSubmit={() => save(target.id)}
              testing={Boolean(testingById?.[target.id])}
              testingResult={testResultById?.[target.id] ?? null}
              saving={saving}
              hasChanges={target.config_fields.some((field) =>
                field.sensitive
                  ? Boolean(values[field.key])
                  : values[field.key] !== original[field.key],
              )}
            />
          );
        })}
      </div>
    </SettingsPageLayout>
  );
}
