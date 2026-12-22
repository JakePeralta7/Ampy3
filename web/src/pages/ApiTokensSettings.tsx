import {
  Alert,
  Badge,
  Button,
  Card,
  ConfirmDialog,
  CopyButton,
  ErrorSummary,
  Field,
  Input,
  SelectField,
} from "@ui";
import { KeyRound, Loader, Plus, RotateCcw, Trash2 } from "lucide-react";
import { useState } from "react";
import type { ApiToken } from "../api/tokens";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import {
  useApiTokens,
  useCreateApiToken,
  useRevokeApiToken,
  useRotateApiToken,
} from "../hooks/useApiTokens";
import { getErrorMessage } from "../lib/utils";

const SCOPE_OPTIONS = [
  { value: "read", label: "Read only" },
  { value: "write", label: "Read and write" },
];

const EXPIRY_OPTIONS = [
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days (default)" },
  { value: "365", label: "365 days (maximum)" },
];

const ROTATION_REASONS: Record<string, string> = {
  age: "older than 90 days",
  expiry: "expires within 30 days",
  expired: "expired",
};

function formatDate(value: string | null): string {
  if (!value) return "Never";
  return new Date(value).toLocaleString();
}

function tokenStatus(token: ApiToken): {
  label: string;
  variant: "success" | "neutral" | "danger";
} {
  if (token.revoked_at) return { label: "Revoked", variant: "neutral" };
  if (new Date(token.expires_at) <= new Date()) return { label: "Expired", variant: "danger" };
  return { label: "Active", variant: "success" };
}

interface RevealedToken {
  name: string;
  token: string;
}

interface PendingAction {
  action: "rotate" | "revoke";
  token: ApiToken;
}

export function ApiTokensSettingsPage() {
  const tokens = useApiTokens();
  const create = useCreateApiToken();
  const rotate = useRotateApiToken();
  const revoke = useRevokeApiToken();

  const [name, setName] = useState("");
  const [scope, setScope] = useState("read");
  const [expiryDays, setExpiryDays] = useState("90");
  const [revealed, setRevealed] = useState<RevealedToken | null>(null);
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [error, setError] = useState<string | null>(null);

  const busy = create.isPending || rotate.isPending || revoke.isPending;

  const handleCreate = async (event: React.FormEvent) => {
    event.preventDefault();
    setError(null);
    try {
      const expires_at = new Date(
        Date.now() + Number(expiryDays) * 24 * 60 * 60 * 1000,
      ).toISOString();
      const created = await create.mutateAsync({
        name: name.trim(),
        scopes: [scope as "read" | "write"],
        expires_at,
      });
      setRevealed({ name: created.name, token: created.token });
      setName("");
    } catch (err) {
      setError(getErrorMessage(err, "Failed to create API token"));
    }
  };

  const handleConfirm = async () => {
    if (!pending) return;
    setError(null);
    try {
      if (pending.action === "rotate") {
        const created = await rotate.mutateAsync({ tokenId: pending.token.id });
        setRevealed({ name: created.name, token: created.token });
      } else {
        await revoke.mutateAsync(pending.token.id);
      }
      setPending(null);
    } catch (err) {
      setError(getErrorMessage(err, "Failed to update API token"));
    }
  };

  return (
    <SettingsPageLayout
      title="API Tokens"
      subtitle="Programmatic access to the Ampy3 API"
      icon={<KeyRound className="h-6 w-6 text-accent-600" />}
      maxWidth="md"
    >
      {error && (
        <Alert variant="danger" className="mb-6">
          {error}
        </Alert>
      )}

      {revealed && (
        <Alert variant="success" className="mb-6 space-y-3">
          <p className="font-medium text-fg">Copy the token for {revealed.name} now</p>
          <p className="text-sm text-fg-muted">
            It is shown once and cannot be recovered. Store it in a secret manager.
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 break-all rounded bg-bg-inset px-3 py-2 font-mono text-sm text-fg">
              {revealed.token}
            </code>
            <CopyButton value={revealed.token} showLabel />
            <Button type="button" variant="ghost" size="sm" onClick={() => setRevealed(null)}>
              Dismiss
            </Button>
          </div>
        </Alert>
      )}

      <Card className="mb-6">
        <h2 className="mb-1 text-section-title text-fg">Create a token</h2>
        <p className="mb-4 text-xs text-fg-muted">
          Tokens act as the owner. Read tokens may call safe methods; write tokens may also change
          data. Token management itself always requires this browser session.
        </p>
        <form onSubmit={handleCreate} className="space-y-4">
          <Field id="token-name" label="Name">
            <Input
              id="token-name"
              value={name}
              maxLength={100}
              placeholder="cli, ci, mobile"
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <div className="grid gap-4 sm:grid-cols-2">
            <SelectField
              id="token-scope"
              label="Scope"
              value={scope}
              onChange={setScope}
              options={SCOPE_OPTIONS}
            />
            <SelectField
              id="token-expiry"
              label="Expires"
              value={expiryDays}
              onChange={setExpiryDays}
              options={EXPIRY_OPTIONS}
            />
          </div>
          <Button
            type="submit"
            variant="primary"
            disabled={busy || name.trim() === ""}
            icon={<Plus size={14} />}
          >
            Create token
          </Button>
        </form>
      </Card>

      <Card>
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-section-title text-fg">Existing tokens</h2>
            <p className="mt-1 text-xs text-fg-muted">
              Revoked and expired tokens stay listed for audit but can no longer authenticate.
            </p>
          </div>
          {tokens.data && <Badge variant="neutral">{tokens.data.length}</Badge>}
        </div>

        {tokens.isLoading && (
          <div className="flex justify-center py-8">
            <Loader className="h-5 w-5 animate-spin text-fg-muted" />
          </div>
        )}

        {tokens.isError && (
          <ErrorSummary
            errors={[{ message: getErrorMessage(tokens.error, "Failed to load API tokens") }]}
            documentTitle="API Tokens"
          />
        )}

        {tokens.data && tokens.data.length === 0 && (
          <p className="py-6 text-center text-sm text-fg-muted">No API tokens yet.</p>
        )}

        {tokens.data && tokens.data.length > 0 && (
          <ul className="divide-y divide-border">
            {tokens.data.map((token) => {
              const status = tokenStatus(token);
              return (
                <li key={token.id} className="flex flex-wrap items-start gap-3 py-4">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-fg">{token.name}</span>
                      <Badge variant={status.variant}>{status.label}</Badge>
                      <Badge variant="neutral">{token.scopes.join(" + ")}</Badge>
                      {token.rotation_due && (
                        <Badge variant="warning" dot>
                          {`Rotation due: ${token.rotation_reasons
                            .map((reason) => ROTATION_REASONS[reason] ?? reason)
                            .join(", ")}`}
                        </Badge>
                      )}
                    </div>
                    <p className="mt-1 text-xs text-fg-muted">
                      {`Created ${formatDate(token.created_at)} · Last used ${formatDate(
                        token.last_used_at,
                      )} · Expires ${formatDate(token.expires_at)}`}
                    </p>
                  </div>
                  <div className="flex gap-2">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      icon={<RotateCcw size={14} />}
                      disabled={busy || token.revoked_at !== null}
                      onClick={() => setPending({ action: "rotate", token })}
                    >
                      Rotate
                    </Button>
                    <Button
                      type="button"
                      variant="danger"
                      size="sm"
                      icon={<Trash2 size={14} />}
                      disabled={busy || token.revoked_at !== null}
                      onClick={() => setPending({ action: "revoke", token })}
                    >
                      Revoke
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </Card>

      <ConfirmDialog
        open={pending !== null}
        onCancel={() => setPending(null)}
        onConfirm={() => void handleConfirm()}
        title={pending?.action === "rotate" ? "Rotate API token?" : "Revoke API token?"}
        message={
          pending?.action === "rotate"
            ? `A replacement for ${pending.token.name} is created and the old token is revoked immediately. The new token is shown once.`
            : `Any client using ${pending?.token.name ?? "this token"} loses access immediately.`
        }
        confirmLabel={pending?.action === "rotate" ? "Rotate token" : "Revoke token"}
        cancelLabel="Cancel"
        variant={pending?.action === "revoke" ? "danger" : "primary"}
        loading={rotate.isPending || revoke.isPending}
      />
    </SettingsPageLayout>
  );
}
