/**
 * Client for the LocalBotz Skills Manager: browse the skills/design
 * registry (github.com/webginet-sys/localbotz-skills or a local
 * folder), install/update/remove into the app-data skills folder,
 * enable/disable. Scripts never auto-run — approval required.
 * Webginet Team original.
 */
import { request } from "./sidecar";

export interface InstalledSkill {
  name: string;
  description: string;
  version: string;
  author: string;
  type: "skill" | "design";
  enabled: boolean;
  files: string[];
  scripts: string[];
  source: string;
  installed_at: string;
  content?: string;
}

export interface RegistryEntry {
  name: string;
  description: string;
  version: string;
  author: string;
  type: "skill" | "design";
  path: string;
  tags: string[];
  installed: boolean;
  installed_version: string;
  update_available: boolean;
  enabled: boolean;
}

export interface SkillsSettings {
  registry_url: string;
  local_path: string;
  default_registry_url: string;
}

export const skillsManager = {
  installed: () =>
    request<{ skills: InstalledSkill[]; settings: SkillsSettings }>(
      "GET", "/skills-manager/installed"),
  updateSettings: (patch: Partial<SkillsSettings>) =>
    request<{ settings: SkillsSettings }>(
      "POST", "/skills-manager/settings", patch),
  registry: (source: string) =>
    request<{
      registry: { name: string; version: string };
      origin: { kind: string; source: string };
      entries: RegistryEntry[];
    }>("GET", `/skills-manager/registry?source=${encodeURIComponent(source)}`),
  install: (name: string, source: string) =>
    request<{ installed: boolean; skill: InstalledSkill }>(
      "POST", "/skills-manager/install", { name, source }),
  remove: (name: string) =>
    request<{ removed: boolean }>(
      "POST", "/skills-manager/remove", { name }),
  setEnabled: (name: string, enabled: boolean) =>
    request<{ name: string; enabled: boolean }>(
      "POST", "/skills-manager/enable", { name, enabled }),
  detail: (name: string) =>
    request<{ skill: InstalledSkill }>(
      "GET", `/skills-manager/detail?name=${encodeURIComponent(name)}`),
  runScript: (name: string, script: string, approved: boolean) =>
    request<{
      ran: boolean; needs_approval?: boolean; note?: string;
      exit_code?: number; stdout?: string; stderr?: string;
    }>("POST", "/skills-manager/run-script", { name, script, approved }),
};
