/**
 * API client for system metadata (version, etc.).
 */

import { apiGet } from "../client";
import type { components } from "../schema";

type Schemas = components["schemas"];

export type SystemInfo = Schemas["VersionResponse"];

export const systemInfoAPI = {
  getVersion: (signal?: AbortSignal): Promise<SystemInfo> =>
    apiGet<SystemInfo>("/v1/system/version", { signal }),
};
