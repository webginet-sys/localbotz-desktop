/** Library client: tool groups + plan + pricing (milestone 6).
 * All calls go through the sidecar's exported `request` — the plan
 * comes from GET /library/plan and the prices from the gateway's
 * public pricing proxied at GET /library/pricing. Prices are never
 * invented here: when the gateway publishes nothing, models is []. */
import { request } from "./sidecar";

export interface ToolGroup {
  name: string;
  permission: string;
  /** False when the group has no real tools yet — shown as
   * "not available yet", never as switchable tools. */
  available: boolean;
  enabled: boolean;
  tools: string[];
  descriptions: Record<string, string>;
}

export interface LibraryPlan {
  plan: string;
  features: string[];
  messaging: boolean;
  /** Max MCP servers on this plan; null means unlimited. */
  mcp_servers: number | null;
  read_only?: boolean;
  reason?: string;
  limits?: {
    devices: number | null;
    bots: number | null;
    routines: number | null;
  };
}

export interface PricingModel {
  id: string;
  owned_by?: string;
  per_1m_input_usd?: number;
  per_1m_output_usd?: number;
}

export interface LibraryPricing {
  currency?: string;
  models?: PricingModel[];
  plans?: { cloud_office_monthly_usd?: number | null };
  note?: string;
}

export function listToolGroups(): Promise<{ groups: ToolGroup[] }> {
  return request<{ groups: ToolGroup[] }>("GET", "/library/tool-groups");
}

export function setToolGroup(group: string, enabled: boolean): Promise<ToolGroup> {
  return request<ToolGroup>("PUT", "/library/tool-groups", { group, enabled });
}

export function getLibraryPlan(): Promise<LibraryPlan> {
  return request<LibraryPlan>("GET", "/library/plan");
}

export function getLibraryPricing(): Promise<LibraryPricing> {
  return request<LibraryPricing>("GET", "/library/pricing");
}
