/**
 * Client for Super-Agents: onboarding journeys, expertise + lessons,
 * channel speak-up rules, morning briefs, proactive proposals,
 * co-written Pages, the cited Resource Library and iterative/debate
 * team modes. Original Webginet Team implementation.
 *
 * Channel bot tokens are sent once to the sidecar, which puts them
 * in the secret store; they are never returned to the UI.
 */
import { request } from "./sidecar";

export interface OnboardingStep {
  id: string; when: string; label: string; done: boolean;
  done_at: string;
}
export interface Onboarding {
  handle: string;
  employee: { name: string; role: string; department: string;
              model: string };
  sources: { kind: string; title: string; chars: number;
             keywords: string[] }[];
  keywords: string[];
  intro_draft: string;
  intro_source: string;
  first_task_suggestion: string;
  steps: OnboardingStep[];
  progress: { done: number; total: number; percent: number };
}
export interface ExpertiseArea {
  score: number; confidence: number; accepted: number;
  corrected: number; rejected: number; last_at: string;
}
export interface Expertise {
  handle: string; overall: number;
  areas: Record<string, ExpertiseArea>;
  decay_half_life_days: number;
}
export interface Lesson {
  id: string; handle: string; skill_area: string; text: string;
  status: string; created_at: string;
}
export interface ChannelRules {
  mention_only: boolean; keywords: string[];
  quiet_hours: { start: string; end: string };
  confidence_threshold: number;
}
export interface Channel {
  id: string; platform: string; platform_label: string;
  name: string; agent_handle: string; external_channel_id: string;
  phone_number_id: string; enabled: boolean;
  permissions: { can_reply: boolean; can_create_tasks: boolean;
                 can_read_history: boolean };
  rules: ChannelRules;
  has_secret: Record<string, boolean>;
  signature_note: string;
}
export interface PlatformInfo {
  label: string; docs: string; token_hint: string;
  signature: string;
}
export interface Proposal {
  id: string; task_ref: string; task_title: string; source: string;
  agent_handle: string; reason: string; status: string;
  created_at: string;
}
export interface PageSection { id: string; heading: string;
                               body: string }
export interface PageEditProposal {
  id: string; section_id: string; heading: string;
  new_body: string; agent_handle: string; rationale: string;
  status: string; diff: string;
}
export interface AgentPage {
  id: string; title: string; sections: PageSection[];
  proposals: PageEditProposal[]; markdown: string;
  version_count: number; updated_at: string; created_by: string;
}
export interface LibraryDoc {
  id: string; title: string; kind: string; source: string;
  chunks: number; added_at: string;
}
export interface Citation {
  doc_id: string; title: string; kind: string; chunk_id: string;
  excerpt: string; score: number; method: string;
}
export interface TeamMessage {
  agent: string; role: string; kind: string; text: string;
  error: string | null;
}
export interface SuperAgentsOverview {
  platforms: Record<string, PlatformInfo>;
  team_modes: string[];
  settings: { auto_assign_opt_in: boolean; parallel_limit: number };
  onboarding: Onboarding[];
  pending_lessons: number;
  pending_proposals: number;
  channels: Channel[];
  pages: { id: string; title: string; versions: number }[];
  library_documents: number;
  expertise_handles: string[];
}

export const superAgents = {
  overview: () =>
    request<SuperAgentsOverview>("GET", "/superagents/overview"),
  updateSettings: (patch: Record<string, unknown>) =>
    request<{ settings: SuperAgentsOverview["settings"] }>(
      "POST", "/superagents/settings", patch),
  startOnboarding: (handle: string,
                    sources: { kind: string; title: string;
                               content: string }[]) =>
    request<Onboarding>("POST", "/superagents/onboarding/start",
                        { handle, sources }),
  completeStep: (handle: string, stepId: string, done: boolean) =>
    request<Onboarding>("POST", "/superagents/onboarding/step",
                        { handle, step_id: stepId, done }),
  recordWorkEvent: (body: Record<string, unknown>) =>
    request<{ expertise: Expertise;
              lesson_candidate: Lesson | null }>(
      "POST", "/superagents/work-event", body),
  expertise: (handle: string) =>
    request<Expertise>("GET",
      `/superagents/expertise?handle=${encodeURIComponent(handle)}`),
  lessons: (status = "") =>
    request<{ lessons: Lesson[] }>("GET",
      `/superagents/lessons${status ? `?status=${status}` : ""}`),
  reviewLesson: (id: string, decision: string) =>
    request<{ lesson: Lesson }>("POST",
      "/superagents/lessons/review", { id, decision }),
  channels: () =>
    request<{ channels: Channel[];
              platforms: Record<string, PlatformInfo> }>(
      "GET", "/superagents/channels"),
  saveChannel: (body: Record<string, unknown>) =>
    request<{ channel: Channel }>("POST",
      "/superagents/channels/save", body),
  deleteChannel: (id: string) =>
    request<{ deleted: boolean; note: string }>("POST",
      "/superagents/channels/delete", { id }),
  brief: (body: Record<string, unknown>) =>
    request<{ brief: { text: string; source: string } }>(
      "POST", "/superagents/brief", body),
  scanProactive: (tasks: unknown[], agents: unknown[]) =>
    request<{ proposals: Proposal[]; note: string }>("POST",
      "/superagents/proactive/scan", { tasks, agents }),
  proposals: () =>
    request<{ proposals: Proposal[] }>("GET",
      "/superagents/proactive/proposals"),
  decideProposal: (id: string, decision: string) =>
    request<{ proposal: Proposal }>("POST",
      "/superagents/proactive/decide", { id, decision }),
  pages: () =>
    request<{ pages: AgentPage[] }>("GET", "/superagents/pages"),
  createPage: (title: string, markdown: string) =>
    request<{ page: AgentPage }>("POST", "/superagents/pages/create",
                                 { title, markdown }),
  updateSection: (pageId: string, sectionId: string, body: string) =>
    request<{ page: AgentPage }>("POST", "/superagents/pages/section",
      { page_id: pageId, section_id: sectionId, body }),
  addSection: (pageId: string, heading: string, body: string) =>
    request<{ page: AgentPage }>("POST",
      "/superagents/pages/section/add",
      { page_id: pageId, heading, body }),
  proposeEdit: (pageId: string, sectionId: string, newBody: string,
                agentHandle: string, rationale: string) =>
    request<{ proposal: PageEditProposal }>("POST",
      "/superagents/pages/propose",
      { page_id: pageId, section_id: sectionId, new_body: newBody,
        agent_handle: agentHandle, rationale }),
  decideEdit: (pageId: string, proposalId: string,
               decision: string) =>
    request<{ page: AgentPage }>("POST", "/superagents/pages/decide",
      { page_id: pageId, proposal_id: proposalId, decision }),
  pageVersions: (id: string) =>
    request<{ versions: { version: number; at: string;
                          note: string }[] }>("GET",
      `/superagents/pages/versions?id=${encodeURIComponent(id)}`),
  pageDiff: (id: string, from: number) =>
    request<{ diff: string }>("GET",
      `/superagents/pages/diff?id=${encodeURIComponent(id)}&from=${from}`),
  restorePage: (pageId: string, version: number) =>
    request<{ page: AgentPage }>("POST", "/superagents/pages/restore",
      { page_id: pageId, version }),
  library: () =>
    request<{ documents: LibraryDoc[] }>("GET",
      "/superagents/library"),
  addLibraryDoc: (title: string, content: string, kind: string) =>
    request<{ document: LibraryDoc }>("POST",
      "/superagents/library/add", { title, content, kind }),
  deleteLibraryDoc: (id: string) =>
    request<{ deleted: boolean }>("POST",
      "/superagents/library/delete", { id }),
  libraryAsk: (question: string) =>
    request<{ answer: string; citations: Citation[];
              source: string }>("POST", "/superagents/library/ask",
                                { question }),
  runTeam: (mode: string, prompt: string,
            agents: { name: string; role: string; model: string }[],
            rounds: number) =>
    request<{ messages: TeamMessage[]; final: string }>("POST",
      "/superagents/team/run", { mode, prompt, agents, rounds }),
};
