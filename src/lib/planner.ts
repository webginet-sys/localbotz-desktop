import { request } from "./sidecar";

export interface Block { id: string; type: string; text: string; checked?: boolean; children?: Block[]; rows?: string[][]; url?: string; collapsed?: boolean }
export interface Prop { id: string; name: string; type: string; options?: string[]; formula?: string; relation_db?: string; relation_prop?: string; rollup_prop?: string; rollup_agg?: string; action?: any }
export interface DbView { id: string; name: string; type: string; group_by?: string; filters?: any[]; filter_logic?: string; sorts?: any[]; chart_type?: string; chart_prop?: string }
export interface PageSummary { id: string; parent_id: string | null; title: string; icon: string; kind: string; favorite: boolean; trashed_at: number | null; created: number; updated: number }
export interface Page extends PageSummary { data: { blocks: Block[]; props: Record<string, any>; properties: Prop[]; views: DbView[]; row_templates: any[]; parent_row?: string } }
export interface Row extends PageSummary { props: Record<string, any>; parent_row?: string }

export const planner = {
  overview: () => request<any>("GET", "/planner/overview"),
  search: (q: string) => request<any>("GET", `/planner/search?q=${encodeURIComponent(q)}`),
  page: (id: string) => request<any>("GET", `/planner/page?id=${id}`),
  create: (b: any) => request<any>("POST", "/planner/page", b),
  update: (b: any) => request<any>("POST", "/planner/page/update", b),
  block: (b: any) => request<any>("POST", "/planner/block", b),
  trash: (id: string, restore = false) => request<any>("POST", "/planner/trash", { id, restore }),
  deleteForever: (id: string) => request<any>("POST", "/planner/delete-forever", { id }),
  restoreVersion: (page_id: string, version_id: string) => request<any>("POST", "/planner/version/restore", { page_id, version_id }),
  comment: (b: any) => request<any>("POST", "/planner/comment", b),
  queryDb: (id: string, view?: any) => request<any>("POST", "/planner/db/query", { id, view }),
  addRow: (b: any) => request<any>("POST", "/planner/db/row", b),
  button: (b: any) => request<any>("POST", "/planner/db/button", b),
  importFile: (filename: string, content_b64: string, parent_id?: string) => request<any>("POST", "/planner/import", { filename, content_b64, parent_id }),
  exportData: (format: string, page_id?: string) => request<any>("POST", "/planner/export", { format, page_id }),
  aiPropose: (page_id: string, prompt: string) => request<any>("POST", "/planner/ai/propose", { page_id, prompt }),
  aiApply: (page_id: string, proposed_markdown: string) => request<any>("POST", "/planner/ai/apply", { page_id, proposed_markdown }),
};

export function download(filename: string, content: string, mime = "text/plain") {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([content], { type: mime }));
  a.download = filename; a.click(); URL.revokeObjectURL(a.href);
}
export async function fileToB64(file: File): Promise<string> {
  const buf = new Uint8Array(await file.arrayBuffer());
  let s = ""; buf.forEach((b) => { s += String.fromCharCode(b); });
  return btoa(s);
}
export const SLASH = [
  ["h1", "Heading 1"], ["h2", "Heading 2"], ["todo", "To-do"], ["code", "Code"],
  ["quote", "Quote"], ["callout", "Callout"], ["toggle", "Toggle"],
  ["table", "Table"], ["divider", "Divider"], ["image", "Image"],
  ["bullet", "Bullet"], ["numbered", "Numbered"], ["text", "Text"],
] as const;
export function renderInline(text: string): string {
  let s = text.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(?<!\*)\*([^*]+)\*(?!\*)/g, "<em>$1</em>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/==(.+?)==/g, "<mark>$1</mark>")
    .replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>')
    .replace(/\[\[([^\]]+)\]\]/g, '<span class="lb-link">[[$1]]</span>');
  return s;
}
