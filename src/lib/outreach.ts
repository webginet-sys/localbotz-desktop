/**
 * Client for LocalBotz Outreach / Lead Generation.
 *
 * Original Webginet Team implementation. Compliant outreach only:
 * companies from OpenStreetMap or CSV import, buying signals read
 * from the company's own website (user-confirmed), decision makers
 * named on company pages, verified-only sending, and an Outbox
 * where nothing sends without the user's approval. Opt-outs are
 * suppressed immediately; daily limit, office-hours window and a
 * pause kill switch guard every send.
 */
import { request } from "./sidecar";

export interface Signal {
  type: string;
  label: string;
  evidence: string;
  source_url: string;
  confirmed: boolean | null;
}

export interface Company {
  id: string;
  name: string;
  category: string;
  city: string;
  address: string;
  phone: string;
  website: string;
  domain: string;
  source: string;
  signals: Signal[];
  status: string;
  notes: string;
  people_count?: number;
  people?: Person[];
}

export type EmailStatus =
  | "verified" | "risky" | "guess" | "invalid" | "unknown";

export interface Person {
  id: string;
  company_id: string;
  company_name?: string;
  name: string;
  role: string;
  email: string;
  email_status: EmailStatus;
  email_source: string;
  source_url: string;
  pattern: string;
  opted_out: boolean;
}

export interface CheckIssue {
  level: "block" | "warn";
  code: string;
  message: string;
}

export interface OutreachMessage {
  id: string;
  person_id: string;
  company_id: string;
  person_name?: string;
  company_name?: string;
  email_status?: string;
  step: number;
  to: string;
  subject: string;
  body: string;
  status: string;
  scheduled_at: string;
  sent_at: string;
  checks: CheckIssue[];
  error: string;
}

export interface Reply {
  id: string;
  person_id: string;
  company_id: string;
  person_name?: string;
  company_name?: string;
  from_email: string;
  subject: string;
  body: string;
  classification: string;
  status: string;
  draft_answer: string;
  received_at: string;
}

export interface InboundLead {
  id: string;
  name: string;
  email: string;
  phone: string;
  company: string;
  message: string;
  source: string;
  status: string;
  created_at: string;
}

export interface OutreachSettings {
  daily_limit: number;
  office_start: string;
  office_end: string;
  weekdays: number[];
  autopilot: boolean;
  autopilot_max_per_day: number;
  paused: boolean;
  sender_name: string;
  sender_company: string;
  sender_address: string;
  offer: string;
  unsubscribe_text: string;
  verifier_provider: string;
  public_base_url: string;
  inbound_configured: boolean;
  verifier_key_set: boolean;
  paid_sources: Record<string, {
    label: string; cost_per_record: number; currency: string;
  }>;
}

export interface TodayState {
  date: string;
  paused: boolean;
  autopilot: boolean;
  sent_today: number;
  daily_limit: number;
  in_office_hours: boolean;
  drafts_waiting_approval: number;
  approved_waiting: number;
  blocked: number;
  replies_needing_action: number;
  interested_replies: number;
  new_inbound: number;
  companies: number;
  people: number;
  verified_people: number;
  scheduled_today: OutreachMessage[];
  meetings_today: { id: string; title: string; starts_at: string }[];
}

export interface Numbers {
  funnel: Record<string, number> & { rates: Record<string, number> };
  series: { date: string; found: number; sent: number; replies: number }[];
  replies_by_class: Record<string, number>;
}

export interface CalendarEvent {
  kind: string;
  id: string;
  title: string;
  company_name?: string;
  starts_at: string;
  status: string;
}

export interface LegalGuide {
  title: string;
  sections: { heading: string; body: string }[];
  note: string;
}

const get = <T,>(path: string) => request<T>("GET", path);
const post = <T,>(path: string, body: unknown = {}) =>
  request<T>("POST", path, body);

export const outreach = {
  today: () => get<TodayState>("/outreach/today"),
  settings: () =>
    get<{ settings: OutreachSettings }>("/outreach/settings"),
  saveSettings: (data: Record<string, unknown>) =>
    post<{ settings: OutreachSettings }>("/outreach/settings", data),
  pause: (paused: boolean) =>
    post<{ settings: OutreachSettings }>("/outreach/pause", { paused }),

  discover: (category: string, city: string, limit: number) =>
    post<{ added: number; duplicates: number; found: number;
           cost: number; source: string }>(
      "/outreach/discover", { category, city, limit }),
  importCsv: (csv: string) =>
    post<{ added: number; duplicates: number; found: number;
           people_added: number }>("/outreach/import-csv", { csv }),
  paidQuote: (provider: string, count: number) =>
    post<{ estimated_cost: number; currency: string; label: string;
           count: number; note: string }>(
      "/outreach/paid-quote", { provider, count }),
  paidRun: (provider: string, category: string, city: string,
            count: number, confirmed: boolean) =>
    post<Record<string, unknown>>("/outreach/paid-run",
      { provider, category, city, count, confirmed }),

  companies: (q = "") =>
    get<{ companies: Company[] }>(
      `/outreach/companies${q ? `?q=${encodeURIComponent(q)}` : ""}`),
  addCompany: (data: Record<string, unknown>) =>
    post<{ added: number; duplicates: number }>(
      "/outreach/companies", data),
  company: (id: string) =>
    post<{ company: Company }>("/outreach/companies/get", { id }),
  research: (id: string) =>
    post<{ company: Company; signals: Signal[];
           decision_makers: { name: string; role: string;
                              source_url: string }[];
           published_emails: string[]; pages_read: string[] }>(
      "/outreach/companies/research", { id }),
  confirmSignal: (id: string, type: string, confirmed: boolean) =>
    post<{ company: Company }>("/outreach/companies/signal",
      { id, type, confirmed }),
  deleteCompany: (id: string) =>
    post<{ ok: boolean }>("/outreach/companies/delete", { id }),

  people: () => get<{ people: Person[] }>("/outreach/people"),
  addPerson: (data: Record<string, unknown>) =>
    post<{ person: Person }>("/outreach/people", data),
  updatePerson: (id: string, data: Record<string, unknown>) =>
    post<{ person: Person }>("/outreach/people/update",
      { id, ...data }),
  suggestEmail: (id: string) =>
    post<{ person: Person; suggested: string; pattern: string;
           alternatives: string[]; note: string }>(
      "/outreach/people/suggest-email", { id }),
  verifyEmail: (id: string) =>
    post<{ status: string; deliverable: boolean; reason: string;
           person?: Person }>(
      "/outreach/people/verify-email", { id }),

  sequences: () =>
    get<{ sequences: { id: string; name: string;
          steps: { delay_days: number; subject: string;
                   body: string }[] }[] }>("/outreach/sequences"),
  draftSequence: (personId: string) =>
    post<{ messages: OutreachMessage[]; ai_used: boolean;
           note: string }>("/outreach/draft-sequence",
      { person_id: personId }),
  messages: (status = "") =>
    get<{ messages: OutreachMessage[] }>(
      `/outreach/messages${status ? `?status=${status}` : ""}`),
  updateMessage: (id: string, data: Record<string, unknown>) =>
    post<{ message: OutreachMessage }>("/outreach/messages/update",
      { id, ...data }),
  approveMessage: (id: string) =>
    post<{ message: OutreachMessage }>("/outreach/messages/approve",
      { id }),
  cancelMessage: (id: string) =>
    post<{ message: OutreachMessage }>("/outreach/messages/cancel",
      { id }),
  sendMessage: (id: string) =>
    post<{ message: OutreachMessage }>("/outreach/messages/send",
      { id }),
  runDue: () =>
    post<{ sent: number; blocked: { id: string; error: string }[];
           errors: { id: string; error: string }[];
           sent_today: number; daily_limit: number;
           paused: boolean }>("/outreach/run-due"),

  replies: () => get<{ replies: Reply[] }>("/outreach/replies"),
  addReply: (data: Record<string, unknown>) =>
    post<{ reply: Reply }>("/outreach/replies", data),
  importInbox: () =>
    post<{ imported: number }>("/outreach/replies/import-inbox"),
  draftAnswer: (id: string) =>
    post<{ reply: Reply }>("/outreach/replies/draft", { id }),
  sendAnswer: (id: string) =>
    post<{ reply: Reply }>("/outreach/replies/send",
      { id, approved: true }),
  bookMeeting: (data: Record<string, unknown>) =>
    post<{ meeting: { id: string } }>("/outreach/meetings", data),

  inbound: () => get<{ leads: InboundLead[] }>("/outreach/inbound"),
  inboundToken: () =>
    post<{ token: string; note: string }>("/outreach/inbound/token"),
  updateInbound: (id: string, status: string) =>
    post<{ lead: InboundLead }>("/outreach/inbound/update",
      { id, status }),
  inboundToCompany: (id: string) =>
    post<{ added: number; duplicates: number }>(
      "/outreach/inbound/to-company", { id }),

  suppression: () =>
    get<{ suppression: { id: string; email: string; domain: string;
          reason: string; created_at: string }[] }>(
      "/outreach/suppression"),
  suppress: (email: string, domain: string) =>
    post<{ entry: { id: string } }>("/outreach/suppression",
      { email, domain }),
  unsuppress: (id: string) =>
    post<{ ok: boolean }>("/outreach/suppression/delete", { id }),

  calendar: (days = 30) =>
    get<{ events: CalendarEvent[] }>(`/outreach/calendar?days=${days}`),
  numbers: (days = 30) =>
    get<Numbers>(`/outreach/numbers?days=${days}`),
  exportCsv: (kind: string) =>
    get<{ csv: string; filename: string }>(
      `/outreach/export?kind=${kind}`),
  guide: () => get<LegalGuide>("/outreach/guide"),
};
