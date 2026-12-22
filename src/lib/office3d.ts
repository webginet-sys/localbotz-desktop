/**
 * Data mapping for the 3D Office Dashboard. Webginet Team original.
 * Pure helpers (no React/Three) so they can be unit-tested with Node.
 * Avatar movement is a visual simulation derived from real LocalBotz
 * statuses (meetings, tasks, hub keys) — it does not track people.
 */
import type { Meeting, SalesEntry, Task } from "./office";
import type { Invoice, Quote } from "./billing";
import type { HubLiveKey } from "./hub";

export type AvatarStatus = "meeting" | "call" | "busy" | "idle" | "offline";
export type Zone = "desk" | "meeting" | "call" | "lounge";

export interface TeamMember {
  id: string;
  name: string;
  role: string;
  kind: "employee" | "agent";
  enabled: boolean;
  requestsThisMonth: number;
  errorsThisMonth: number;
  openTasks: number;
  status: AvatarStatus;
  zone: Zone;
  statusNote: string;
}

export const STATUS_COLORS: Record<AvatarStatus, string> = {
  meeting: "#7c3aed",
  call: "#0284c7",
  busy: "#059669",
  idle: "#d97706",
  offline: "#94a3b8",
};

export const STATUS_LABELS: Record<AvatarStatus, string> = {
  meeting: "In a meeting",
  call: "On a call",
  busy: "Working",
  idle: "Available",
  offline: "Offline / disabled",
};

const ZONE_FOR_STATUS: Record<AvatarStatus, Zone> = {
  meeting: "meeting",
  call: "call",
  busy: "desk",
  idle: "lounge",
  offline: "desk",
};

function sameName(a: string, b: string): boolean {
  return a.trim().toLowerCase() === b.trim().toLowerCase() && a.trim() !== "";
}

function meetingLive(m: Meeting, now: Date): boolean {
  if (!m.starts_at) return false;
  const start = new Date(m.starts_at).getTime();
  if (Number.isNaN(start)) return false;
  const end = m.ends_at ? new Date(m.ends_at).getTime() : start + 60 * 60_000;
  const t = now.getTime();
  return t >= start - 10 * 60_000 && t <= (Number.isNaN(end) ? start + 3600_000 : end);
}

/** Derive one member's simulated status from real meetings/tasks. */
export function avatarStatus(
  name: string,
  enabled: boolean,
  meetings: Meeting[],
  tasks: Task[],
  now: Date = new Date(),
): { status: AvatarStatus; note: string } {
  if (!enabled) return { status: "offline", note: "Key disabled in Hub" };
  const live = meetings.find(
    (m) => meetingLive(m, now) && m.attendees.some((a) => sameName(a, name)),
  );
  if (live) return { status: "meeting", note: live.title || "Meeting now" };
  const mine = tasks.filter((t) => sameName(t.assignee, name) && t.status !== "done");
  const call = mine.find(
    (t) => t.status === "in_progress" && /call|phone/i.test(`${t.type} ${t.title}`),
  );
  if (call) return { status: "call", note: call.title };
  const busy = mine.find((t) => t.status === "in_progress" || t.status === "review");
  if (busy) return { status: "busy", note: busy.title };
  if (mine.length) return { status: "idle", note: `${mine.length} open task(s)` };
  return { status: "idle", note: "Available" };
}

/** Team = hub employee/agent keys plus named people from office data. */
export function buildTeam(
  keys: HubLiveKey[],
  meetings: Meeting[],
  tasks: Task[],
  sales: SalesEntry[],
  now: Date = new Date(),
): TeamMember[] {
  const members: TeamMember[] = [];
  const seen = new Set<string>();
  const add = (m: Omit<TeamMember, "status" | "zone" | "statusNote" | "openTasks">) => {
    const key = m.name.trim().toLowerCase();
    if (!key || seen.has(key)) return;
    seen.add(key);
    const { status, note } = avatarStatus(m.name, m.enabled, meetings, tasks, now);
    members.push({
      ...m,
      status,
      zone: ZONE_FOR_STATUS[status],
      statusNote: note,
      openTasks: tasks.filter((t) => sameName(t.assignee, m.name) && t.status !== "done").length,
    });
  };
  for (const k of keys) {
    add({
      id: `key-${k.id}`,
      name: k.name || "Agent",
      role: k.role || "agent",
      kind: /agent|bot|coder|video/i.test(k.role || "") ? "agent" : "employee",
      enabled: k.enabled !== false,
      requestsThisMonth: k.month?.requests ?? k.requestsThisMonth ?? 0,
      errorsThisMonth: k.month?.errors ?? 0,
    });
  }
  const people = new Set<string>();
  tasks.forEach((t) => t.assignee && people.add(t.assignee));
  meetings.forEach((m) => m.attendees.forEach((a) => a && people.add(a)));
  sales.forEach((s) => s.salesperson && people.add(s.salesperson));
  for (const name of people) {
    add({
      id: `person-${name.toLowerCase().replace(/\s+/g, "-")}`,
      name,
      role: "team",
      kind: "employee",
      enabled: true,
      requestsThisMonth: 0,
      errorsThisMonth: 0,
    });
  }
  return members.slice(0, 24);
}

// -- Pipeline ---------------------------------------------------------

export type DealStage = "lead" | "quoted" | "negotiation" | "won" | "lost";
export const DEAL_STAGES: { id: DealStage; label: string; color: string }[] = [
  { id: "lead", label: "Lead", color: "#64748b" },
  { id: "quoted", label: "Quoted", color: "#0284c7" },
  { id: "negotiation", label: "Negotiation", color: "#d97706" },
  { id: "won", label: "Won", color: "#059669" },
  { id: "lost", label: "Lost", color: "#dc2626" },
];

export interface Deal {
  id: string;
  source: "quotation" | "sale";
  title: string;
  client: string;
  amount: number;
  currency: string;
  stage: DealStage;
  rawStatus: string;
  owner: string;
}

export function quoteStage(status: string): DealStage {
  switch ((status || "").toLowerCase()) {
    case "sent": return "quoted";
    case "accepted": case "converted": return "won";
    case "rejected": case "expired": return "lost";
    default: return "lead";
  }
}

export function saleStage(status: string): DealStage {
  const s = (status || "").toLowerCase();
  if (["won", "paid", "closed_won", "completed"].includes(s)) return "won";
  if (["lost", "rejected", "cancelled", "canceled"].includes(s)) return "lost";
  if (["negotiation", "negotiating", "follow_up", "followup"].includes(s)) return "negotiation";
  if (["sent", "quoted", "quote"].includes(s)) return "quoted";
  return "lead";
}

/** Status value to write back when a deal card is dropped on a stage. */
export function stageToStatus(source: Deal["source"], stage: DealStage): string {
  if (source === "quotation") {
    return { lead: "draft", quoted: "sent", negotiation: "sent", won: "accepted", lost: "rejected" }[stage];
  }
  return { lead: "lead", quoted: "quoted", negotiation: "negotiation", won: "won", lost: "lost" }[stage];
}

export function buildDeals(quotes: Quote[], sales: SalesEntry[]): Deal[] {
  const deals: Deal[] = quotes.map((q) => ({
    id: q.id,
    source: "quotation",
    title: q.title || q.project || q.number || "Quotation",
    client: q.client_company || q.client_name || "Client",
    amount: q.total || 0,
    currency: q.currency || "",
    stage: quoteStage(q.status),
    rawStatus: q.status,
    owner: "",
  }));
  for (const s of sales) {
    deals.push({
      id: s.id,
      source: "sale",
      title: s.item || "Sale",
      client: s.client || "Client",
      amount: s.amount || 0,
      currency: s.currency || "",
      stage: saleStage(s.status),
      rawStatus: s.status,
      owner: s.salesperson || "",
    });
  }
  return deals;
}

export function pipelineTotals(deals: Deal[]): Record<DealStage, { count: number; value: number }> {
  const out = Object.fromEntries(
    DEAL_STAGES.map((s) => [s.id, { count: 0, value: 0 }]),
  ) as Record<DealStage, { count: number; value: number }>;
  for (const d of deals) {
    out[d.stage].count += 1;
    out[d.stage].value += d.amount;
  }
  return out;
}

// -- Contacts ---------------------------------------------------------

export interface Contact {
  name: string;
  deals: number;
  quotes: number;
  invoices: number;
  openTasks: number;
  meetings: number;
  value: number;
  currency: string;
  unpaid: number;
}

export function buildContacts(
  quotes: Quote[],
  invoices: Invoice[],
  sales: SalesEntry[],
  tasks: Task[],
  meetings: Meeting[],
): Contact[] {
  const map = new Map<string, Contact>();
  const get = (name: string, currency = ""): Contact | null => {
    const n = (name || "").trim();
    if (!n) return null;
    const key = n.toLowerCase();
    if (!map.has(key)) {
      map.set(key, {
        name: n, deals: 0, quotes: 0, invoices: 0, openTasks: 0,
        meetings: 0, value: 0, currency, unpaid: 0,
      });
    }
    const c = map.get(key)!;
    if (!c.currency && currency) c.currency = currency;
    return c;
  };
  for (const q of quotes) {
    const c = get(q.client_company || q.client_name, q.currency);
    if (c) { c.quotes += 1; c.deals += 1; c.value += q.total || 0; }
  }
  for (const inv of invoices) {
    const c = get(inv.client_company || inv.client_name, inv.currency);
    if (c) { c.invoices += 1; c.unpaid += inv.balance || 0; }
  }
  for (const s of sales) {
    const c = get(s.client, s.currency);
    if (c) { c.deals += 1; c.value += s.amount || 0; }
  }
  for (const t of tasks) {
    const c = get(t.client);
    if (c && t.status !== "done") c.openTasks += 1;
  }
  for (const m of meetings) {
    const c = get(m.client);
    if (c) c.meetings += 1;
  }
  return [...map.values()].sort((a, b) => b.value - a.value);
}

// -- Scene layout -----------------------------------------------------

/** Desk grid positions (x, z) for up to 12 desks in the open area. */
export function deskPosition(index: number): { x: number; z: number } {
  const col = index % 4;
  const row = Math.floor(index / 4) % 3;
  return { x: -6.6 + col * 3.1, z: -2.6 + row * 2.9 };
}

export const ZONE_SPOTS: Record<Zone, { x: number; z: number }[]> = {
  desk: Array.from({ length: 12 }, (_, i) => {
    const d = deskPosition(i);
    return { x: d.x, z: d.z + 1.15 };
  }),
  meeting: [
    { x: 6.2, z: -3.4 }, { x: 7.6, z: -3.4 }, { x: 6.2, z: -1.4 },
    { x: 7.6, z: -1.4 }, { x: 5.2, z: -2.4 }, { x: 8.6, z: -2.4 },
  ],
  call: [{ x: 6.4, z: 3.4 }, { x: 8.2, z: 3.4 }, { x: 6.4, z: 5.2 }],
  lounge: [
    { x: -6.8, z: 4.6 }, { x: -4.6, z: 5.2 }, { x: -2.4, z: 4.6 },
    { x: -0.2, z: 5.2 }, { x: 2.0, z: 4.6 },
  ],
};

/** Assign each member a standing spot in their zone (wraps if full). */
export function assignSpots(members: TeamMember[]): Map<string, { x: number; z: number }> {
  const counters: Record<Zone, number> = { desk: 0, meeting: 0, call: 0, lounge: 0 };
  const out = new Map<string, { x: number; z: number }>();
  members.forEach((m, i) => {
    const spots = ZONE_SPOTS[m.zone];
    const spot = m.zone === "desk"
      ? ZONE_SPOTS.desk[i % ZONE_SPOTS.desk.length]
      : spots[counters[m.zone]++ % spots.length];
    out.set(m.id, spot);
  });
  return out;
}

/** Simple corridor path: out to the walkway, across, then to target. */
export function walkPath(
  from: { x: number; z: number },
  to: { x: number; z: number },
): { x: number; z: number }[] {
  if (Math.hypot(to.x - from.x, to.z - from.z) < 0.05) return [to];
  const walkwayZ = 1.9;
  return [
    { x: from.x, z: walkwayZ },
    { x: to.x, z: walkwayZ },
    to,
  ].filter((p, i, arr) => i === 0 || Math.hypot(p.x - arr[i - 1].x, p.z - arr[i - 1].z) > 0.05);
}

export function initials(name: string): string {
  return name.trim().split(/\s+/).slice(0, 2).map((w) => w[0]?.toUpperCase() || "").join("") || "?";
}
