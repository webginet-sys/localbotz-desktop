import { request } from "./sidecar";

/** Design Intelligence client — design memory, website analysis,
 * strategy, evaluation and the approval-gated workflow. */
export interface DesignPattern {
  id: string; title: string; category: string; module: string;
  page_type: string; component_type: string; visual_style: string;
  status: string; source: string; quality: number;
  confidence: number; relevance: number; guidance: string;
  do?: string; dont?: string; rank?: number;
  history?: { event: string; detail: string; created: string }[];
}

export const designIntelligence = {
  overview: () => request<any>("GET", "/design-intelligence/overview"),
  search: (q: string, module = "", status = "") =>
    request<any>("GET",
      `/design-intelligence/search?q=${encodeURIComponent(q)}` +
      `&module=${encodeURIComponent(module)}` +
      `&status=${encodeURIComponent(status)}&limit=40`),
  pattern: (id: string) =>
    request<any>("GET",
      `/design-intelligence/pattern?id=${encodeURIComponent(id)}`),
  setStatus: (id: string, status: string) =>
    request<any>("POST", "/design-intelligence/pattern/status",
      { id, status }),
  analyze: (b: any) =>
    request<any>("POST", "/design-intelligence/analyze", b),
  strategy: (b: any) =>
    request<any>("POST", "/design-intelligence/strategy", b),
  evaluate: (b: any) =>
    request<any>("POST", "/design-intelligence/evaluate", b),
  evaluations: () =>
    request<any>("GET", "/design-intelligence/evaluations"),
  tokens: (style = "modern-saas") =>
    request<any>("GET",
      `/design-intelligence/tokens?style=${encodeURIComponent(style)}`),
  workflow: (b: any) =>
    request<any>("POST", "/design-intelligence/workflow", b),
  workflows: () =>
    request<any>("GET", "/design-intelligence/workflows"),
  decideWorkflow: (id: string, decision: string) =>
    request<any>("POST", "/design-intelligence/workflow/decide",
      { id, decision }),
};
