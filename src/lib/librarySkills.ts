import { request } from "./sidecar";

export type SkillScope = "marketplace" | "workspace" | "global";

export interface Skill {
  id: string;
  name: string;
  description: string;
  scope: SkillScope;
  path: string;
  updated_at: number;
}

export interface SkillDetail extends Skill {
  content: string;
}

export interface SkillsList {
  marketplace: Skill[];
  workspace: Skill[];
  global: Skill[];
}

export const skillsApi = {
  list: () => request<SkillsList>("GET", "/library/skills"),
  get: (id: string) =>
    request<SkillDetail>("GET", `/library/skills/${encodeURIComponent(id)}`),
  import: (body: {
    name: string;
    scope: "workspace" | "global";
    source: "text" | "file";
    content: string;
    filename?: string;
  }) => request<Skill>("POST", "/library/skills/import", body),
  update: (id: string, body: { name?: string; content?: string }) =>
    request<Skill>("PATCH", `/library/skills/${encodeURIComponent(id)}`, body),
  remove: (id: string) =>
    request<{ ok: boolean }>("DELETE", `/library/skills/${encodeURIComponent(id)}`),
};
