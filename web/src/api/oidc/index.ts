/**
 * API client for optional OIDC single sign-on.
 */

import { apiGet } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type OidcConfig = Schemas["OidcConfigResponse"];

export const oidcAPI = {
  /**
   * Public probe so the login page knows whether to render the SSO action.
   * Suppressed from the global unauthorized redirect: /login runs without a
   * session, and a probe failure simply hides the action.
   */
  getConfig: (signal?: AbortSignal) =>
    apiGet<OidcConfig>("/auth/oidc/config", { suppressUnauthorized: true, signal }),
};
