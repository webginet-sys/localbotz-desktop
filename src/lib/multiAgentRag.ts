import { request } from "./sidecar";

/** Multi-Agent RAG client — cost-gated research across memory,
 * local files, Planner, design memory, supplied web pages and
 * configured cloud connectors, answered only from cited evidence. */
export interface RagSource {
  id: string; name: string; specialist: string; mcp_tool: string;
  available: boolean; status: string; detail: string;
}

export interface RagEvidence {
  citation: number; source: string; specialist: string;
  title: string; snippet: string; ref: string;
  score: number; rank_score: number; retrieved_at: string;
}

export const multiAgentRag = {
  overview: () => request<any>("GET", "/multi-agent-rag/overview"),
  plan: (b: any) => request<any>("POST", "/multi-agent-rag/plan", b),
  search: (b: any) =>
    request<any>("POST", "/multi-agent-rag/search", b),
  ask: (b: any) => request<any>("POST", "/multi-agent-rag/ask", b),
  history: () =>
    request<any>("GET", "/multi-agent-rag/history?limit=30"),
  run: (id: string) =>
    request<any>("GET",
      `/multi-agent-rag/run?id=${encodeURIComponent(id)}`),
  deleteRun: (id: string) =>
    request<any>("POST", "/multi-agent-rag/run/delete", { id }),
};
