import { Alert, Button, Card, Field, Input, SetupStep } from "@ui";
import { AlertCircle, Loader2, Server, Wifi, WifiOff } from "lucide-react";
import type { PlexResource, TargetInfo } from "../../api/settings";
import { ICONS } from "../../lib/icons";

interface TargetSetupStepProps {
  requireAuth: boolean;
  fetchingServers: boolean;
  serversError: string | null;
  servers: PlexResource[];
  selectedTarget: { serverIdx: number; connIdx: number } | null;
  onSelectTarget: (target: { serverIdx: number; connIdx: number }) => void;
  onRefreshServers: () => void;
  manualMode: boolean;
  targetInfos: TargetInfo[];
  targetType: string;
  manualConfig: Record<string, string>;
  targetErrors: Record<string, string>;
  selectedTargetInfo: TargetInfo | undefined;
  onManualConfigChange: (key: string, value: string) => void;
  onSelectManualTarget: (id: string) => void;
  onBackToSelection: () => void;
}

/** Second wizard step: discovered Plex servers (auth) or manual target config. */
export function TargetSetupStep({
  requireAuth,
  fetchingServers,
  serversError,
  servers,
  selectedTarget,
  onSelectTarget,
  onRefreshServers,
  manualMode,
  targetInfos,
  targetType,
  manualConfig,
  targetErrors,
  selectedTargetInfo,
  onManualConfigChange,
  onSelectManualTarget,
  onBackToSelection,
}: TargetSetupStepProps) {
  return (
    <SetupStep
      heading="Set up your sync target"
      intro={
        requireAuth
          ? "You're authenticated with Plex. Select the Media Server to sync to:"
          : "Authentication is disabled. Configure your target server manually."
      }
    >
      {requireAuth ? (
        // Auth mode: Select from discovered Plex servers
        <div className="space-y-4">
          {fetchingServers && (
            <div className="flex flex-col items-center gap-3 py-8">
              <Loader2 className="h-6 w-6 animate-spin text-accent-500" />
              <p className="text-sm text-fg-muted">Fetching your Plex servers...</p>
            </div>
          )}

          {serversError && !fetchingServers && (
            <Alert variant="error" className="text-center space-y-3">
              <AlertCircle className="h-8 w-8 mx-auto" />
              <p className="text-sm text-fg">{serversError}</p>
              <Button type="button" variant="ghost" size="sm" onClick={onRefreshServers}>
                Retry
              </Button>
            </Alert>
          )}

          {!fetchingServers && !serversError && servers.length > 0 && (
            <div className="space-y-3">
              {servers.map((server, si) => (
                <Card
                  key={server.client_identifier}
                  variant="bordered"
                  className="divide-y divide-border"
                >
                  <div className="px-5 py-3">
                    <h3 className="font-semibold text-fg text-sm">{server.name}</h3>
                    {!server.owned && <span className="text-xs text-fg-subtle">Shared server</span>}
                  </div>
                  {server.connections.map((conn, ci) => {
                    const isSelected =
                      selectedTarget?.serverIdx === si && selectedTarget?.connIdx === ci;
                    return (
                      <Button
                        type="button"
                        variant="ghost"
                        key={conn.uri}
                        onClick={() =>
                          onSelectTarget({
                            serverIdx: si,
                            connIdx: ci,
                          })
                        }
                        className={`w-full justify-start gap-3 rounded-none px-5 py-3 h-auto text-left hover:bg-bg-muted ${
                          isSelected ? "bg-accent-50! hover:bg-accent-50!" : ""
                        }`}
                      >
                        <div
                          className={`shrink-0 w-5 h-5 rounded-full border-2 flex items-center justify-center ${
                            isSelected ? "border-accent-500" : "border-border"
                          }`}
                        >
                          {isSelected && <div className="w-2.5 h-2.5 rounded-full bg-accent-500" />}
                        </div>
                        <div className="flex-1 min-w-0">
                          <p className="text-sm text-fg truncate">{conn.uri}</p>
                        </div>
                        {conn.local ? (
                          <span className="shrink-0 inline-flex items-center gap-1 text-xs font-medium text-success-500 bg-success-50 rounded-full px-2 py-0.5">
                            <Wifi size={10} />
                            Local
                          </span>
                        ) : (
                          <span className="shrink-0 inline-flex items-center gap-1 text-xs font-medium text-fg-subtle bg-bg-muted rounded-full px-2 py-0.5">
                            <WifiOff size={10} />
                            Remote
                          </span>
                        )}
                      </Button>
                    );
                  })}
                </Card>
              ))}
            </div>
          )}

          {!fetchingServers && !serversError && servers.length === 0 && (
            <Alert variant="warning" className="text-center space-y-4">
              <AlertCircle className="h-10 w-10 mx-auto" />
              <p className="text-sm text-fg">No Plex Media Servers found on your account.</p>
              <p className="text-xs text-fg-muted">
                Make sure you have a Plex Media Server set up and you're logged into the same Plex
                account.
              </p>
              <Button type="button" variant="ghost" size="sm" onClick={onRefreshServers}>
                Retry Discovery
              </Button>
            </Alert>
          )}
        </div>
      ) : (
        // No-auth mode: Manual configuration (Plex or Jellyfin)
        <div className="space-y-4">
          {!manualMode ? (
            <div className="flex gap-4 mb-4">
              {targetInfos.map((target) => {
                const iconSrc = (ICONS as Record<string, string>)[target.id.toLowerCase()];
                return (
                  <Button
                    key={target.id}
                    type="button"
                    variant={targetType === target.id ? "primary" : "secondary"}
                    onClick={() => onSelectManualTarget(target.id)}
                    className="flex-1 h-auto py-2"
                  >
                    <span className="flex flex-col items-center gap-1">
                      {iconSrc ? (
                        <img src={iconSrc} alt="" width={16} height={16} />
                      ) : (
                        <Server className="h-4 w-4" />
                      )}
                      {target.name}
                    </span>
                  </Button>
                );
              })}
            </div>
          ) : (
            <div className="space-y-4 animate-fade-in">
              <div className="space-y-4">
                {selectedTargetInfo?.config_fields.map((field) => (
                  <Field
                    key={field.key}
                    id={field.key}
                    label={
                      <>
                        {field.label}
                        {field.required && <span className="text-danger-500"> *</span>}
                      </>
                    }
                    hint={field.hint || undefined}
                    error={targetErrors[field.key]}
                  >
                    <Input
                      id={field.key}
                      type={field.type}
                      placeholder={field.placeholder || undefined}
                      value={manualConfig[field.key] ?? ""}
                      onChange={(e) => onManualConfigChange(field.key, e.target.value)}
                    />
                  </Field>
                ))}
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={onBackToSelection}
                className="underline underline-offset-2"
              >
                Back to target selection
              </Button>
            </div>
          )}
        </div>
      )}
    </SetupStep>
  );
}
