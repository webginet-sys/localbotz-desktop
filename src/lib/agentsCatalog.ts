/**
 * Client for the LocalBotz Agents catalog. Verified agents are
 * written and checked by the Webginet Team; Public agents come
 * from the Marketplace registry and are validated (manifest,
 * checksum, safety scan) in the sidecar before they are added as
 * AI Employees.
 */
import { request } from "./sidecar";
import type { Employee } from "./employees";

export type AgentsTab = "all" | "verified" | "public";

export interface CatalogAgent {
  id: string;
  source: "verified" | "public";
  verified: boolean;
  name: string;
  handle: string;
  description: string;
  category: string;
  category_label: string;
  department: string;
  author: string;
  avatar: { emoji: string; color: string };
  model: string;
  skills: string[];
  tools: string[];
  tags: string[];
  featured: boolean;
  added: boolean;
  version?: string;
  installed?: boolean;
  system_prompt?: string;
  planner?: boolean;
  planner_templates?: { name: string; kind: string;
    view?: string }[];
}

export interface CatalogCategory {
  id: string;
  label: string;
  icon: string;
  color: string;
  count: number;
}

export interface AgentsCatalog {
  tab: AgentsTab;
  counts: { all: number; verified: number; public: number };
  categories: CatalogCategory[];
  featured: CatalogAgent[];
  agents: CatalogAgent[];
  note: string;
}

export const agentsCatalog = {
  catalog: (tab: AgentsTab, q = "", category = "") => {
    const qs = new URLSearchParams(
      Object.entries({ tab, q, category }).filter(([, v]) => v) as
        [string, string][]).toString();
    return request<AgentsCatalog>("GET",
      `/agents-catalog${qs ? `?${qs}` : ""}`);
  },
  detail: (id: string) =>
    request<{ agent: CatalogAgent }>("GET",
      `/agents-catalog/agent?id=${encodeURIComponent(id)}`),
  add: (id: string) =>
    request<{ added: boolean; already_added: boolean;
              employee: Employee; message: string }>(
      "POST", "/agents-catalog/add", { id }),
};
