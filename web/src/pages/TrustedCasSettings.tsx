import {
  Alert,
  Badge,
  Button,
  Card,
  type Column,
  ConfirmDialog,
  DataTable,
  Dialog,
  EmptyState,
  Field,
  FileDropZone,
  Input,
  LoadingSpinner,
  Skeleton,
  Textarea,
} from "@ui";
import { Eye, Lock, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { ApiError, fieldErrorsOf } from "../api/client";
import type { TrustedCA } from "../api/trusted-cas";
import { SettingsPageLayout } from "../components/Settings/SettingsPageLayout";
import { ErrorBanner } from "../components/ui/ErrorBanner";
import {
  useCreateTrustedCA,
  useDeleteTrustedCA,
  useTrustedCADetail,
  useTrustedCAs,
} from "../hooks/useTrustedCas";
import { getErrorMessage } from "../lib/utils";

const PEM_PLACEHOLDER = "-----BEGIN CERTIFICATE-----\n...\n-----END CERTIFICATE-----";
const PRIVATE_KEY_MARKER = /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----/;
const MAX_CERTIFICATE_BYTES = 256 * 1024;
const ADD_FORM_ID = "trusted-ca-add-form";

interface FieldErrors {
  name?: string;
  content?: string;
}

function validateContent(content: string): string | null {
  if (!content.trim()) return "Certificate content is required.";
  if (PRIVATE_KEY_MARKER.test(content)) {
    return "Private keys are not accepted; provide PEM-encoded certificates only.";
  }
  if (!content.includes("-----BEGIN CERTIFICATE-----")) {
    return "Content must be valid PEM-encoded X.509 certificate(s).";
  }
  return null;
}

function formatAddedDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

function shortFingerprint(fingerprint: string): string {
  return `${fingerprint.slice(0, 16)}…`;
}

export function TrustedCasSettingsPage() {
  const trustedCAs = useTrustedCAs();
  const create = useCreateTrustedCA();
  const remove = useDeleteTrustedCA();

  const [addOpen, setAddOpen] = useState(false);
  const [name, setName] = useState("");
  const [content, setContent] = useState("");
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({});
  const [formError, setFormError] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);

  const [detailTarget, setDetailTarget] = useState<TrustedCA | null>(null);
  const detail = useTrustedCADetail(detailTarget?.id ?? null);

  const [deleteTarget, setDeleteTarget] = useState<TrustedCA | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const resetAddForm = () => {
    setName("");
    setContent("");
    setFieldErrors({});
    setFormError(null);
    setUploadError(null);
  };

  const openAddDialog = () => {
    resetAddForm();
    setAddOpen(true);
  };

  const closeAddDialog = () => {
    if (create.isPending) return;
    setAddOpen(false);
    resetAddForm();
  };

  const clearFieldError = (field: keyof FieldErrors) => {
    setFieldErrors((prev) => (prev[field] ? { ...prev, [field]: undefined } : prev));
  };

  const handleFiles = (files: File[]) => {
    const file = files[0];
    if (!file) return;
    setUploadError(null);
    void file
      .text()
      .then((text) => {
        if (PRIVATE_KEY_MARKER.test(text)) {
          setContent("");
          clearFieldError("content");
          setUploadError("Private keys are not accepted. Upload a PEM certificate file only.");
          return;
        }
        if (!text.includes("-----BEGIN CERTIFICATE-----")) {
          setContent("");
          clearFieldError("content");
          setUploadError("Invalid file: the file does not appear to be a PEM certificate.");
          return;
        }
        setContent(text);
        clearFieldError("content");
        setName((prev) => prev.trim() || file.name.replace(/\.(pem|crt|cer)$/i, ""));
      })
      .catch(() => {
        setUploadError("Could not read the selected file.");
      });
  };

  const handleCreate = async (event: React.FormEvent) => {
    event.preventDefault();
    const errors: FieldErrors = {};
    const trimmedName = name.trim();
    if (!trimmedName) errors.name = "Name is required.";
    const contentError = validateContent(content);
    if (contentError) errors.content = contentError;
    setFieldErrors(errors);
    setFormError(null);
    if (Object.keys(errors).length > 0) return;

    try {
      await create.mutateAsync({ name: trimmedName, content });
      toast.success("Trusted CA added");
      setAddOpen(false);
      resetAddForm();
    } catch (err) {
      const serverFields = err instanceof ApiError ? fieldErrorsOf(err) : {};
      const known: FieldErrors = {};
      if (serverFields.name) known.name = serverFields.name;
      if (serverFields.content) known.content = serverFields.content;
      if (known.name || known.content) {
        setFieldErrors(known);
      } else {
        setFormError(getErrorMessage(err, "Failed to add trusted CA"));
      }
    }
  };

  const closeDeleteDialog = () => {
    if (remove.isPending) return;
    setDeleteTarget(null);
    setDeleteError(null);
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    setDeleteError(null);
    try {
      await remove.mutateAsync(deleteTarget.id);
      toast.success("Trusted CA deleted");
      setDeleteTarget(null);
    } catch (err) {
      setDeleteError(getErrorMessage(err, "Failed to delete trusted CA"));
    }
  };

  const closeDetailDialog = () => {
    setDetailTarget(null);
  };

  const columns: Column<TrustedCA>[] = [
    {
      id: "name",
      header: "Name",
      sortable: true,
      sortValue: (row) => row.name,
      cell: (row) => <span className="font-medium break-words text-fg">{row.name}</span>,
    },
    {
      id: "fingerprint",
      header: "Fingerprint",
      cell: (row) => (
        <code className="text-xs text-fg-muted" title={row.fingerprint}>
          {shortFingerprint(row.fingerprint)}
        </code>
      ),
    },
    {
      id: "created_at",
      header: "Added",
      sortable: true,
      sortValue: (row) => row.created_at,
      cell: (row) => (
        <span className="text-sm text-fg-muted">{formatAddedDate(row.created_at)}</span>
      ),
    },
    {
      id: "actions",
      header: "Actions",
      cell: (row) => (
        <div className="flex items-center gap-1">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`View ${row.name} certificate`}
            title="View certificate"
            onClick={() => setDetailTarget(row)}
          >
            <Eye className="h-4 w-4" aria-hidden="true" />
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Delete ${row.name}`}
            title="Delete CA"
            onClick={() => {
              setDeleteError(null);
              setDeleteTarget(row);
            }}
          >
            <Trash2 className="h-4 w-4 text-danger-500" aria-hidden="true" />
          </Button>
        </div>
      ),
    },
  ];

  return (
    <SettingsPageLayout
      title="Trusted CAs"
      subtitle="Custom certificate authorities used for outbound TLS verification"
      icon={<Lock className="h-6 w-6 text-accent-600" />}
      actions={
        <Button
          type="button"
          variant="primary"
          icon={<Plus size={14} aria-hidden="true" />}
          onClick={openAddDialog}
          className="pointer-coarse:touch-target"
        >
          Add CA
        </Button>
      }
    >
      <Card padding="none">
        <div className="flex flex-wrap items-start justify-between gap-3 p-5">
          <div className="min-w-0">
            <h2 className="text-section-title text-fg">Certificate authorities</h2>
            <p className="mt-1 text-xs text-fg-muted">
              Certificates added here are trusted in addition to the public root store for Lidarr,
              OIDC sign-in, Plex, and Jellyfin connections. Changes apply to new connections.
            </p>
          </div>
          {trustedCAs.data && <Badge variant="neutral">{trustedCAs.data.length}</Badge>}
        </div>

        {trustedCAs.isLoading && (
          <div role="status" aria-live="polite" className="space-y-3 px-5 pb-5">
            <Skeleton variant="text" lines={3} />
            <span className="sr-only">Loading trusted CAs…</span>
          </div>
        )}

        {trustedCAs.isError && (
          <div className="px-5 pb-5">
            <ErrorBanner
              error={getErrorMessage(trustedCAs.error, "Failed to load trusted CAs")}
              onRetry={() => void trustedCAs.refetch()}
            />
          </div>
        )}

        {trustedCAs.data && !trustedCAs.isLoading && (
          <div className="px-2 pb-2 sm:px-5 sm:pb-5">
            <DataTable
              columns={columns}
              data={trustedCAs.data}
              keyExtractor={(row) => row.id}
              caption="Trusted CA certificates"
              emptyState={
                <EmptyState
                  icon={<ShieldCheck className="h-5 w-5" aria-hidden="true" />}
                  title="No trusted CAs configured"
                  description="Add a certificate authority so Ampy3 can verify TLS connections to services using a private CA."
                  action={
                    <Button
                      type="button"
                      variant="secondary"
                      icon={<Plus size={14} aria-hidden="true" />}
                      onClick={openAddDialog}
                      className="pointer-coarse:touch-target"
                    >
                      Add CA
                    </Button>
                  }
                />
              }
              renderCard={(row) => (
                <div className="min-w-0 space-y-3 px-4 py-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="min-w-0 font-medium break-words text-fg">{row.name}</span>
                    <Badge variant="neutral">CA</Badge>
                  </div>
                  <dl className="space-y-1 text-sm">
                    <div className="flex flex-wrap gap-x-2">
                      <dt className="text-fg-muted">Fingerprint</dt>
                      <dd className="min-w-0">
                        <code className="break-all text-xs text-fg-muted" title={row.fingerprint}>
                          {shortFingerprint(row.fingerprint)}
                        </code>
                      </dd>
                    </div>
                    <div className="flex flex-wrap gap-x-2">
                      <dt className="text-fg-muted">Added</dt>
                      <dd className="text-fg-muted">{formatAddedDate(row.created_at)}</dd>
                    </div>
                  </dl>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      type="button"
                      variant="secondary"
                      size="sm"
                      aria-label={`View ${row.name} certificate`}
                      onClick={() => setDetailTarget(row)}
                      className="pointer-coarse:touch-target"
                    >
                      <Eye className="h-4 w-4" aria-hidden="true" />
                      View
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-label={`Delete ${row.name}`}
                      onClick={() => {
                        setDeleteError(null);
                        setDeleteTarget(row);
                      }}
                      className="pointer-coarse:touch-target"
                    >
                      <Trash2 className="h-4 w-4 text-danger-500" aria-hidden="true" />
                      Delete
                    </Button>
                  </div>
                </div>
              )}
            />
          </div>
        )}
      </Card>

      <Dialog
        open={addOpen}
        onOpenChange={(open) => {
          if (!open) closeAddDialog();
          else setAddOpen(true);
        }}
        title="Add Trusted CA"
        description="Upload or paste one or more PEM-encoded certificate authority certificates."
        maxWidth="max-w-xl"
        footer={
          <>
            <Button
              type="button"
              variant="secondary"
              onClick={closeAddDialog}
              disabled={create.isPending}
            >
              Cancel
            </Button>
            <Button type="submit" form={ADD_FORM_ID} variant="primary" loading={create.isPending}>
              Add CA
            </Button>
          </>
        }
      >
        <form id={ADD_FORM_ID} onSubmit={handleCreate} className="space-y-4" noValidate>
          {formError && (
            <Alert variant="error" role="alert">
              <p className="text-sm">{formError}</p>
            </Alert>
          )}
          <Field
            id="trusted-ca-name"
            label="Name"
            hint="A short label to identify this certificate authority."
            error={fieldErrors.name}
          >
            <Input
              id="trusted-ca-name"
              value={name}
              maxLength={100}
              placeholder="e.g. Internal Lidarr CA"
              autoComplete="off"
              disabled={create.isPending}
              onChange={(event) => {
                setName(event.target.value);
                clearFieldError("name");
              }}
            />
          </Field>
          <Field
            id="trusted-ca-content"
            label="Certificate (PEM)"
            hint="Paste PEM-encoded CERTIFICATE blocks or upload a .pem, .crt or .cer file (max 256 KiB)."
            error={fieldErrors.content}
          >
            <Textarea
              id="trusted-ca-content"
              value={content}
              maxLength={MAX_CERTIFICATE_BYTES}
              rows={8}
              spellCheck={false}
              placeholder={PEM_PLACEHOLDER}
              className="min-h-40 font-mono text-xs"
              disabled={create.isPending}
              onChange={(event) => {
                setContent(event.target.value);
                clearFieldError("content");
              }}
            />
          </Field>
          <FileDropZone
            accept=".pem,.crt,.cer"
            maxSizeBytes={MAX_CERTIFICATE_BYTES}
            onFiles={handleFiles}
            onReject={(_file, reason) =>
              setUploadError(
                reason === "size"
                  ? "File is too large; the maximum size is 256 KiB."
                  : "Invalid file type. Use a .pem, .crt or .cer file.",
              )
            }
            disabled={create.isPending}
            title="Upload a certificate file"
            hint="PEM, CRT or CER up to 256 KiB"
            error={uploadError ?? undefined}
          />
        </form>
      </Dialog>

      <Dialog
        open={detailTarget !== null}
        onOpenChange={(open) => {
          if (!open) closeDetailDialog();
        }}
        title={detailTarget?.name ?? "Certificate details"}
        description="Trusted CA certificate details"
        maxWidth="max-w-2xl"
        footer={
          <Button type="button" variant="secondary" onClick={closeDetailDialog}>
            Close
          </Button>
        }
      >
        {detail.isLoading && <LoadingSpinner text="Loading certificate…" />}
        {detail.isError && (
          <ErrorBanner
            error={getErrorMessage(detail.error, "Failed to load certificate")}
            onRetry={() => void detail.refetch()}
          />
        )}
        {detail.data && (
          <div className="flex flex-col gap-4">
            <div className="min-w-0">
              <p className="text-xs font-medium text-fg-muted">Fingerprint (SHA-256)</p>
              <code className="break-all text-xs text-fg">{detail.data.fingerprint}</code>
            </div>
            <div className="min-w-0">
              <p className="text-xs font-medium text-fg-muted">Certificate content</p>
              <pre className="mt-1 max-h-64 overflow-auto rounded-lg bg-bg-muted p-3 text-xs break-all whitespace-pre-wrap text-fg">
                {detail.data.content}
              </pre>
            </div>
          </div>
        )}
      </Dialog>

      <ConfirmDialog
        open={deleteTarget !== null}
        onCancel={closeDeleteDialog}
        onConfirm={() => void handleDelete()}
        title="Delete CA certificate?"
        description={
          deleteTarget
            ? `Remove "${deleteTarget.name}" from trusted CAs? Future TLS connections that rely on this certificate authority will fail until it is added again.`
            : undefined
        }
        error={
          deleteError ? (
            <Alert variant="error" role="alert">
              <p className="text-sm">{deleteError}</p>
            </Alert>
          ) : undefined
        }
        confirmLabel="Delete CA certificate"
        cancelLabel="Cancel"
        variant="danger"
        loading={remove.isPending}
      />
    </SettingsPageLayout>
  );
}
