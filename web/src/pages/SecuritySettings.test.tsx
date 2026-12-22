import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expectNoSeriousAxeViolations } from "@ui/test/axe";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { settingsAPI } from "../api/settings";
import { useSettingsForm } from "../hooks/useSettingsForm";
import { SecuritySettingsPage } from "./SecuritySettings";

vi.mock("../hooks/useSettingsForm", () => ({ useSettingsForm: vi.fn() }));
vi.mock("../api/settings", () => ({
  settingsAPI: {
    rotateSecretKey: vi.fn(),
  },
}));

const useSettingsFormMock = vi.mocked(useSettingsForm);
const rotateSecretKey = vi.mocked(settingsAPI.rotateSecretKey);

const BASE_VALUES = {
  require_auth: true,
  oidc_enabled: false,
  oidc_issuer_url: "",
  oidc_client_id: "",
  oidc_redirect_uri: "",
  oidc_allowed_groups: "",
};

let lastPayload: Record<string, unknown> | null = null;
const saveMock = vi.fn();
const setFieldMock = vi.fn();
const resetMock = vi.fn();
const clearFieldErrorMock = vi.fn();
const setErrorMock = vi.fn();

function setupForm({
  values = BASE_VALUES,
  settings = {},
  fieldErrors = {},
  restartRequired = [],
  isDirty = false,
  saveResult = true,
}: {
  values?: Record<string, unknown>;
  settings?: Record<string, unknown>;
  fieldErrors?: Record<string, string>;
  restartRequired?: string[];
  isDirty?: boolean;
  saveResult?: boolean;
} = {}) {
  lastPayload = null;
  saveMock.mockImplementation(async (build: (values: Record<string, unknown>) => unknown) => {
    lastPayload = build(values) as Record<string, unknown>;
    return saveResult;
  });
  useSettingsFormMock.mockReturnValue({
    values,
    settings: {
      secret_key_set: true,
      oidc_client_secret_set: false,
      ...settings,
    },
    loading: false,
    saving: false,
    error: null,
    fieldErrors,
    isDirty,
    restartRequired,
    success: false,
    setField: setFieldMock,
    clearFieldError: clearFieldErrorMock,
    reset: resetMock,
    save: saveMock,
    setError: setErrorMock,
    setSuccess: vi.fn(),
    reload: vi.fn(async () => {}),
  } as never);
}

function submitForm() {
  fireEvent.click(screen.getByRole("button", { name: /save changes/i }));
}

describe("SecuritySettings", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setupForm();
    Object.assign(navigator, {
      clipboard: { writeText: vi.fn(async () => {}) },
    });
  });

  describe("secret rotation", () => {
    it("requires confirmation spelling out session invalidation before rotating", async () => {
      render(<SecuritySettingsPage />);

      fireEvent.click(screen.getByRole("button", { name: /rotate secret key/i }));

      expect(await screen.findByText(/invalidates every existing session/i)).toBeInTheDocument();
      expect(rotateSecretKey).not.toHaveBeenCalled();
    });

    it("rotates on confirm, then clears the new key from the DOM on copy", async () => {
      rotateSecretKey.mockResolvedValue({
        success: true,
        message: "rotated",
        new_secret_key: "brand-new-secret-key",
      });
      render(<SecuritySettingsPage />);

      fireEvent.click(screen.getByRole("button", { name: /rotate secret key/i }));
      const confirmButtons = await screen.findAllByRole("button", { name: "Rotate Secret Key" });
      fireEvent.click(confirmButtons[confirmButtons.length - 1]);

      expect(await screen.findByText("brand-new-secret-key")).toBeInTheDocument();
      expect(rotateSecretKey).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByRole("button", { name: /copy/i }));

      await waitFor(() =>
        expect(screen.queryByText("brand-new-secret-key")).not.toBeInTheDocument(),
      );
      expect(navigator.clipboard.writeText).toHaveBeenCalledWith("brand-new-secret-key");
    });
  });

  describe("SSO / OIDC settings", () => {
    it("renders the configured state without exposing the stored client secret", () => {
      setupForm({
        values: {
          ...BASE_VALUES,
          oidc_enabled: true,
          oidc_issuer_url: "https://issuer.example.test",
          oidc_client_id: "ampy3",
          oidc_redirect_uri: "https://ampy3.example.test/api/auth/oidc/callback",
          oidc_allowed_groups: "operators",
        },
        settings: { oidc_client_secret_set: true },
      });
      render(<SecuritySettingsPage />);

      expect(screen.getByText("SSO / OpenID Connect")).toBeInTheDocument();
      expect(screen.getByText("Configured")).toBeInTheDocument();
      const secretInput = screen.getByLabelText("Client Secret") as HTMLInputElement;
      expect(secretInput.value).toBe("");
      expect(secretInput.type).toBe("password");
      expect(secretInput.placeholder).toBe("Leave blank to keep the stored secret");
      expect(screen.queryByText(/••••/)).not.toBeInTheDocument();
      expect(
        screen.getByText("Stored encrypted; the value is never displayed."),
      ).toBeInTheDocument();
    });

    it("omits oidc_client_secret when the field is left blank (keep stored secret)", async () => {
      setupForm({ settings: { oidc_client_secret_set: true }, isDirty: true });
      render(<SecuritySettingsPage />);

      submitForm();

      await waitFor(() => expect(saveMock).toHaveBeenCalledTimes(1));
      expect(lastPayload).not.toBeNull();
      expect(lastPayload).not.toHaveProperty("oidc_client_secret");
      expect(lastPayload).toMatchObject({
        oidc_enabled: false,
        oidc_issuer_url: "",
        oidc_client_id: "",
        oidc_redirect_uri: "",
        oidc_allowed_groups: "",
      });
    });

    it("sends a non-empty replacement secret and clears the input after saving", async () => {
      setupForm({ settings: { oidc_client_secret_set: true } });
      render(<SecuritySettingsPage />);

      const secretInput = screen.getByLabelText("Client Secret") as HTMLInputElement;
      fireEvent.change(secretInput, { target: { value: "replacement-secret-value" } });
      expect(screen.getByText(/will replace the stored client secret/i)).toBeInTheDocument();

      submitForm();

      await waitFor(() => expect(saveMock).toHaveBeenCalledTimes(1));
      expect(lastPayload).toMatchObject({ oidc_client_secret: "replacement-secret-value" });
      await waitFor(() => expect(secretInput.value).toBe(""));
      expect(setFieldMock).not.toHaveBeenCalledWith("oidc_client_secret", expect.anything());
    });

    it("sends explicit null when the configured secret is marked for clearing", async () => {
      setupForm({ settings: { oidc_client_secret_set: true } });
      render(<SecuritySettingsPage />);

      fireEvent.click(screen.getByLabelText(/clear stored client secret on save/i));
      expect(screen.getByText(/will be cleared on save/i)).toBeInTheDocument();

      submitForm();

      await waitFor(() => expect(saveMock).toHaveBeenCalledTimes(1));
      expect(lastPayload).toMatchObject({ oidc_client_secret: null });
      await waitFor(() =>
        expect(screen.getByLabelText(/clear stored client secret on save/i)).not.toBeChecked(),
      );
    });

    it("does not offer clear when no secret is configured", () => {
      setupForm({ settings: { oidc_client_secret_set: false } });
      render(<SecuritySettingsPage />);

      expect(
        screen.queryByLabelText(/clear stored client secret on save/i),
      ).not.toBeInTheDocument();
      expect(screen.getByText("Not configured")).toBeInTheDocument();
    });

    it("validates required OIDC fields and renders an accessible focused error summary", async () => {
      setupForm({
        isDirty: true,
        values: { ...BASE_VALUES, oidc_enabled: true },
      });
      render(<SecuritySettingsPage />);

      submitForm();

      const heading = await screen.findByText("Please fix the following problems");
      const summary = heading.closest('[role="alert"]') as HTMLElement;
      expect(summary).not.toBeNull();
      await waitFor(() => expect(summary).toHaveFocus());
      expect(screen.getAllByText("Issuer URL is required when SSO is enabled")).toHaveLength(2);
      expect(
        screen.getByRole("link", { name: "Issuer URL is required when SSO is enabled" }),
      ).toHaveAttribute("href", "#oidc-issuer-url");
      expect(screen.getAllByText("Client ID is required when SSO is enabled")).toHaveLength(2);
      expect(screen.getAllByText("Redirect URI is required when SSO is enabled")).toHaveLength(2);
      expect(document.title).toBe("Error: Security");
      expect(saveMock).not.toHaveBeenCalled();
    });

    it("clears stale local validation errors when the field is edited", async () => {
      setupForm({
        isDirty: true,
        values: {
          ...BASE_VALUES,
          oidc_enabled: true,
          oidc_client_id: "ampy3",
          oidc_redirect_uri: "https://ampy3.example.test/api/auth/oidc/callback",
        },
      });
      render(<SecuritySettingsPage />);
      submitForm();
      expect(await screen.findByText("Please fix the following problem")).toBeInTheDocument();

      fireEvent.change(screen.getByLabelText("Issuer URL"), {
        target: { value: "https://issuer.example.test" },
      });

      await waitFor(() =>
        expect(
          screen.queryByText("Issuer URL is required when SSO is enabled"),
        ).not.toBeInTheDocument(),
      );
      expect(screen.queryByText("Please fix the following problem")).not.toBeInTheDocument();
      expect(document.title).not.toBe("Error: Security");
    });

    it("maps server field-keyed validation errors inline and in the summary", () => {
      setupForm({
        fieldErrors: {
          oidc_issuer_url: "OIDC Issuer URL must be an absolute http(s) URL",
        },
      });
      render(<SecuritySettingsPage />);

      expect(screen.getAllByText("OIDC Issuer URL must be an absolute http(s) URL")).toHaveLength(
        2,
      );
      expect(
        screen.getByRole("link", { name: "OIDC Issuer URL must be an absolute http(s) URL" }),
      ).toHaveAttribute("href", "#oidc-issuer-url");
    });

    it("clears a server client-secret error when the secret input changes or is cleared", () => {
      setupForm({
        settings: { oidc_client_secret_set: true },
        fieldErrors: { oidc_client_secret: "Client secret is too long" },
      });
      render(<SecuritySettingsPage />);

      const secretInput = screen.getByLabelText("Client Secret");
      fireEvent.change(secretInput, { target: { value: "replacement" } });
      expect(clearFieldErrorMock).toHaveBeenCalledWith("oidc_client_secret");

      clearFieldErrorMock.mockClear();
      fireEvent.click(screen.getByLabelText(/clear stored client secret on save/i));
      expect(clearFieldErrorMock).toHaveBeenCalledWith("oidc_client_secret");
    });

    it("enables Discard when dirty and discards local secret/validation state", async () => {
      setupForm({ settings: { oidc_client_secret_set: true }, isDirty: false });
      render(<SecuritySettingsPage />);

      const resetButton = screen.getByRole("button", { name: "Discard" });
      expect(resetButton).toBeDisabled();

      const secretInput = screen.getByLabelText("Client Secret") as HTMLInputElement;
      fireEvent.change(secretInput, { target: { value: "replacement" } });
      expect(resetButton).toBeEnabled();

      fireEvent.click(screen.getByLabelText(/clear stored client secret on save/i));
      expect(secretInput.value).toBe("");

      fireEvent.click(resetButton);
      expect(resetMock).toHaveBeenCalledTimes(1);
      expect(secretInput.value).toBe("");
      expect(screen.getByLabelText(/clear stored client secret on save/i)).not.toBeChecked();
      expect(resetButton).toBeDisabled();
    });

    it("shows Discard enabled and clears local validation errors when discard is clicked", async () => {
      setupForm({
        values: { ...BASE_VALUES, oidc_enabled: true },
        isDirty: true,
      });
      render(<SecuritySettingsPage />);
      submitForm();
      expect(await screen.findByText("Please fix the following problems")).toBeInTheDocument();

      fireEvent.click(screen.getByRole("button", { name: "Discard" }));
      expect(resetMock).toHaveBeenCalledTimes(1);
      await waitFor(() =>
        expect(screen.queryByText("Please fix the following problems")).not.toBeInTheDocument(),
      );
      expect(
        screen.queryByText("Issuer URL is required when SSO is enabled"),
      ).not.toBeInTheDocument();
    });
  });
});

describe("SecuritySettings accessibility", () => {
  it("has no serious axe violations", async () => {
    setupForm();
    const { container } = render(<SecuritySettingsPage />);
    await expectNoSeriousAxeViolations(container);
  });
});
