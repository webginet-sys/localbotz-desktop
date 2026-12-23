/**
 * Client for the LocalBotz Marketplace (Agents / MCP Servers /
 * Skills). Catalog = localbotz-skills registry + labelled built-in
 * samples. Installs are checksum + safety-scan validated in the
 * sidecar; scripts are stored, never auto-run. Original Webginet
 * Team implementation.
 */
import { request } from "./sidecar";

export type MarketplaceKind = "agent" | "mcp" | "skill";

export interface CatalogEntry {
  id: string; kind: MarketplaceKind; name: string;
  description: string; author: string; version: string;
  tags: string[]; sample: boolean; source: string;
  rating: number | null; rating_count: number;
  rating_is_sample?: boolean; your_rating?: number | null;
  your_rating_count?: number;
  activity: { installs: number | null; updated_at: string };
  stability: "stable" | "beta" | "experimental";
  checksum: string; installed: boolean;
  update_available?: boolean;
}
export interface Catalog {
  entries: CatalogEntry[]; registry_error: string;
  registry_repo: string; note: string;
}
export interface InstalledEntry {
  kind: string; name: string; version: string; author: string;
  installed_at: string; path: string; files: string[];
  scripts: string[];
  safety: { verdict: string;
            findings: { file: string; severity: string;
                        finding: string }[] };
}
export interface CreatorProfile {
  name: string; bio: string; website: string; handle: string;
}
export interface PublishResult {
  manifest: Record<string, unknown>;
  zip_path: string; zip_base64: string;
  registry_entry: Record<string, unknown>;
  submit_guide: string[];
  safety: { verdict: string };
}

export const marketplace = {
  catalog: (params: { q?: string; kind?: string; tag?: string;
                      stability?: string; sort?: string;
                      source?: string }) => {
    const qs = new URLSearchParams(
      Object.entries(params).filter(([, v]) => v) as
        [string, string][]).toString();
    return request<Catalog>("GET",
      `/marketplace/catalog${qs ? `?${qs}` : ""}`);
  },
  installed: () =>
    request<{ installed: InstalledEntry[];
              creator: CreatorProfile }>(
      "GET", "/marketplace/installed"),
  install: (entryId: string, source = "") =>
    request<{ installed: boolean; name: string; note?: string;
              via?: string }>("POST", "/marketplace/install",
                              { entry_id: entryId, source }),
  installManifest: (manifest: Record<string, unknown>) =>
    request<{ installed: boolean; name: string; note?: string }>(
      "POST", "/marketplace/install", { manifest }),
  uninstall: (kind: string, name: string) =>
    request<{ removed: boolean }>("POST", "/marketplace/uninstall",
                                  { kind, name }),
  rate: (entryId: string, stars: number) =>
    request<{ your_average: number }>("POST", "/marketplace/rate",
                                      { entry_id: entryId, stars }),
  publish: (manifest: Record<string, unknown>) =>
    request<PublishResult>("POST", "/marketplace/publish",
                           { manifest }),
  creator: () =>
    request<{ creator: CreatorProfile }>("GET",
                                         "/marketplace/creator"),
  updateCreator: (patch: Partial<CreatorProfile>) =>
    request<{ creator: CreatorProfile }>("POST",
                                         "/marketplace/creator",
                                         patch),
};
