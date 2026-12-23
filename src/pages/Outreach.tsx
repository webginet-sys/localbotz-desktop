import { useCallback, useEffect, useState } from "react";
import {
  outreach,
  type CalendarEvent,
  type Company,
  type InboundLead,
  type LegalGuide,
  type Numbers,
  type OutreachMessage,
  type OutreachSettings,
  type Person,
  type Reply,
  type TodayState,
} from "../lib/outreach";

type Tab = "today" | "outbound" | "inbound" | "people" | "calendar"
  | "numbers" | "setup";
const TABS: { id: Tab; label: string }[] = [
  { id: "today", label: "Today" },
  { id: "outbound", label: "Outbound" },
  { id: "inbound", label: "Inbound" },
  { id: "people", label: "People & Companies" },
  { id: "calendar", label: "Calendar" },
  { id: "numbers", label: "Numbers" },
  { id: "setup", label: "Set up" },
];

const badge = (status: string) => {
  const colors: Record<string, string> = {
    verified: "bg-emerald-100 text-emerald-800",
    risky: "bg-amber-100 text-amber-800",
    guess: "bg-orange-100 text-orange-800",
    invalid: "bg-red-100 text-red-800",
    sent: "bg-emerald-100 text-emerald-800",
    approved: "bg-sky-100 text-sky-800",
    scheduled: "bg-sky-100 text-sky-800",
    draft: "bg-gray-100 text-gray-700",
    blocked: "bg-red-100 text-red-800",
    failed: "bg-red-100 text-red-800",
    interested: "bg-emerald-100 text-emerald-800",
    opt_out: "bg-red-100 text-red-800",
  };
  return (
    <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${
      colors[status] ?? "bg-gray-100 text-gray-700"}`}>
      {status.replace("_", " ")}
    </span>
  );
};

function downloadCsv(filename: string, csv: string) {
  const url = URL.createObjectURL(
    new Blob([csv], { type: "text/csv" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export default function Outreach({ readOnly }: { readOnly?: boolean }) {
  const [tab, setTab] = useState<Tab>("today");
  const [today, setToday] = useState<TodayState | null>(null);
  const [companies, setCompanies] = useState<Company[]>([]);
  const [people, setPeople] = useState<Person[]>([]);
  const [messages, setMessages] = useState<OutreachMessage[]>([]);
  const [replies, setReplies] = useState<Reply[]>([]);
  const [leads, setLeads] = useState<InboundLead[]>([]);
  const [events, setEvents] = useState<CalendarEvent[]>([]);
  const [numbers, setNumbers] = useState<Numbers | null>(null);
  const [settings, setSettings] = useState<OutreachSettings | null>(null);
  const [guide, setGuide] = useState<LegalGuide | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [t, c, p, m, r, l, e, n, s, g] = await Promise.all([
        outreach.today(), outreach.companies(), outreach.people(),
        outreach.messages(), outreach.replies(), outreach.inbound(),
        outreach.calendar(), outreach.numbers(), outreach.settings(),
        outreach.guide(),
      ]);
      setToday(t); setCompanies(c.companies); setPeople(p.people);
      setMessages(m.messages); setReplies(r.replies);
      setLeads(l.leads); setEvents(e.events); setNumbers(n);
      setSettings(s.settings); setGuide(g);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const act = async (fn: () => Promise<string>) => {
    setBusy(true); setError("");
    try {
      setNotice(await fn());
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">Outreach &amp; Lead Generation</h1>
          <p className="page-sub">
            Find local companies, spot buying signals, write personal
            sequences — nothing sends without your approval, and only
            to verified addresses.
          </p>
        </div>
        {settings && (
          <button
            className={settings.paused ? "btn-primary" : "btn-ghost"}
            disabled={readOnly || busy}
            onClick={() => act(async () => {
              await outreach.pause(!settings.paused);
              return settings.paused
                ? "Sending resumed."
                : "Sending paused — kill switch on. Nothing will send.";
            })}>
            {settings.paused ? "▶ Resume sending" : "⏸ Pause sending"}
          </button>
        )}
      </div>

      <div className="mt-4 flex flex-wrap gap-1" role="tablist">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      {notice && (
        <div className="card mt-4 border-emerald-300">{notice}</div>
      )}
      {error && (
        <div className="card mt-4 border-red-300 text-red-700">
          {error}
        </div>
      )}
      {settings?.paused && (
        <div className="card mt-4 border-amber-300">
          ⏸ Sending is paused. Drafts and approvals still work;
          nothing leaves this computer until you resume.
        </div>
      )}

      <div className="mt-4">
        {tab === "today" && today && (
          <TodayTab today={today} busy={busy} readOnly={readOnly}
            act={act} go={setTab} />
        )}
        {tab === "outbound" && (
          <OutboundTab messages={messages} replies={replies}
            busy={busy} readOnly={readOnly} act={act} />
        )}
        {tab === "inbound" && (
          <InboundTab leads={leads} busy={busy} readOnly={readOnly}
            act={act} />
        )}
        {tab === "people" && (
          <PeopleTab companies={companies} people={people}
            busy={busy} readOnly={readOnly} act={act} />
        )}
        {tab === "calendar" && <CalendarTab events={events} />}
        {tab === "numbers" && numbers && (
          <NumbersTab numbers={numbers} act={act} />
        )}
        {tab === "setup" && settings && (
          <SetupTab settings={settings} guide={guide} busy={busy}
            readOnly={readOnly} act={act} />
        )}
      </div>
    </div>
  );
}

type Act = (fn: () => Promise<string>) => Promise<void>;

function Stat({ label, value, hint }: {
  label: string; value: React.ReactNode; hint?: string;
}) {
  return (
    <div className="card">
      <div className="text-2xl font-bold">{value}</div>
      <div className="text-sm font-medium">{label}</div>
      {hint && <div className="text-xs text-gray-500">{hint}</div>}
    </div>
  );
}

function TodayTab({ today, busy, readOnly, act, go }: {
  today: TodayState; busy: boolean; readOnly?: boolean;
  act: Act; go: (t: Tab) => void;
}) {
  return (
    <div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Sent today"
          value={`${today.sent_today} / ${today.daily_limit}`}
          hint={today.in_office_hours
            ? "Inside office hours" : "Outside office hours"} />
        <Stat label="Drafts waiting approval"
          value={today.drafts_waiting_approval}
          hint="Nothing sends without you" />
        <Stat label="Replies needing action"
          value={today.replies_needing_action}
          hint={`${today.interested_replies} interested`} />
        <Stat label="New inbound leads" value={today.new_inbound} />
        <Stat label="Companies found" value={today.companies} />
        <Stat label="People" value={today.people}
          hint={`${today.verified_people} verified addresses`} />
        <Stat label="Approved / scheduled"
          value={today.approved_waiting}
          hint={today.blocked ? `${today.blocked} blocked` : ""} />
        <Stat label="Meetings today"
          value={today.meetings_today.length} />
      </div>
      <div className="mt-4 flex flex-wrap gap-2">
        <button className="btn-primary" disabled={readOnly || busy}
          onClick={() => act(async () => {
            const r = await outreach.runDue();
            return `Sent ${r.sent}. ${r.blocked.length} blocked by ` +
              `pre-send checks, ${r.errors.length} errors.`;
          })}>
          Send due approved emails
        </button>
        <button className="btn-ghost" onClick={() => go("people")}>
          Find companies
        </button>
        <button className="btn-ghost" onClick={() => go("outbound")}>
          Review outbox
        </button>
      </div>
      {today.scheduled_today.length > 0 && (
        <div className="card mt-4">
          <h2 className="section-title">Scheduled today</h2>
          {today.scheduled_today.map((m) => (
            <div key={m.id} className="flex justify-between py-1 text-sm">
              <span>{m.subject} → {m.to}</span>
              {badge(m.status)}
            </div>
          ))}
        </div>
      )}
      {today.meetings_today.map((m) => (
        <div key={m.id} className="card mt-2 text-sm">
          🤝 {m.title} · {new Date(m.starts_at).toLocaleString()}
        </div>
      ))}
    </div>
  );
}

function OutboundTab({ messages, replies, busy, readOnly, act }: {
  messages: OutreachMessage[]; replies: Reply[];
  busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [editing, setEditing] = useState<string>("");
  const [draft, setDraft] = useState({ subject: "", body: "" });
  const [replyText, setReplyText] = useState(
    { from_email: "", subject: "", body: "" });
  const [meetingAt, setMeetingAt] = useState("");

  return (
    <div className="space-y-4">
      <section>
        <h2 className="section-title">
          Outbox — approve before anything sends
        </h2>
        {messages.length === 0 && (
          <p className="text-sm text-gray-500">
            No drafts yet. Find a company, research it, then draft a
            sequence for a verified person.
          </p>
        )}
        {messages.map((m) => (
          <div key={m.id} className="card mb-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <strong>Step {m.step}</strong>
              <span>{m.person_name || m.to} · {m.company_name}</span>
              {badge(m.status)}
              {m.email_status && badge(m.email_status)}
              <span className="text-gray-500">
                {new Date(m.scheduled_at).toLocaleString()}
              </span>
            </div>
            {editing === m.id ? (
              <div className="mt-2 space-y-2">
                <input className="input" value={draft.subject}
                  onChange={(e) => setDraft(
                    { ...draft, subject: e.target.value })} />
                <textarea className="input" rows={7} value={draft.body}
                  onChange={(e) => setDraft(
                    { ...draft, body: e.target.value })} />
                <button className="btn-primary" disabled={busy}
                  onClick={() => act(async () => {
                    await outreach.updateMessage(m.id, draft);
                    setEditing("");
                    return "Draft saved (approval reset).";
                  })}>Save draft</button>
              </div>
            ) : (
              <>
                <div className="mt-1 font-medium">{m.subject}</div>
                <pre className="mt-1 whitespace-pre-wrap text-sm">
                  {m.body}
                </pre>
              </>
            )}
            {(m.checks ?? []).map((c, i) => (
              <div key={i} className={`text-xs ${
                c.level === "block" ? "text-red-600" : "text-amber-600"}`}>
                {c.level === "block" ? "⛔" : "⚠️"} {c.message}
              </div>
            ))}
            {m.error && (
              <div className="text-xs text-red-600">{m.error}</div>
            )}
            {m.status !== "sent" && m.status !== "cancelled" && (
              <div className="mt-2 flex flex-wrap gap-2">
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => {
                    setEditing(m.id);
                    setDraft({ subject: m.subject, body: m.body });
                  }}>Edit</button>
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.approveMessage(m.id);
                    return "Approved. It will send when due, inside " +
                      "office hours and under the daily limit.";
                  })}>Approve</button>
                <button className="btn-primary"
                  disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.approveMessage(m.id);
                    await outreach.sendMessage(m.id);
                    return `Sent to ${m.to}.`;
                  })}>Approve &amp; send now</button>
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.cancelMessage(m.id);
                    return "Cancelled.";
                  })}>Cancel</button>
              </div>
            )}
          </div>
        ))}
      </section>

      <section>
        <h2 className="section-title">Replies</h2>
        <div className="mb-2 flex flex-wrap gap-2">
          <button className="btn-ghost" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await outreach.importInbox();
              return `Imported ${r.imported} replies from the inbox.`;
            })}>Import from inbox (IMAP)</button>
        </div>
        <div className="card mb-3 space-y-2">
          <div className="text-sm font-medium">Paste a reply</div>
          <input className="input" placeholder="From email"
            value={replyText.from_email}
            onChange={(e) => setReplyText(
              { ...replyText, from_email: e.target.value })} />
          <input className="input" placeholder="Subject"
            value={replyText.subject}
            onChange={(e) => setReplyText(
              { ...replyText, subject: e.target.value })} />
          <textarea className="input" rows={3} placeholder="Their reply"
            value={replyText.body}
            onChange={(e) => setReplyText(
              { ...replyText, body: e.target.value })} />
          <button className="btn-primary" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await outreach.addReply(replyText);
              setReplyText({ from_email: "", subject: "", body: "" });
              return `Reply classified as ${r.reply.classification}.`;
            })}>Classify reply</button>
        </div>
        {replies.map((r) => (
          <div key={r.id} className="card mb-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <strong>{r.person_name || r.from_email}</strong>
              <span>{r.company_name}</span>
              {badge(r.classification)} {badge(r.status)}
            </div>
            <div className="mt-1 text-sm font-medium">{r.subject}</div>
            <p className="whitespace-pre-wrap text-sm">{r.body}</p>
            {r.draft_answer && (
              <pre className="mt-2 whitespace-pre-wrap rounded bg-gray-50 p-2 text-sm dark:bg-slate-800">
                {r.draft_answer}
              </pre>
            )}
            {r.classification !== "opt_out"
              && r.status !== "answered" && (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.draftAnswer(r.id);
                    return "Answer drafted for your approval.";
                  })}>Draft answer</button>
                {r.draft_answer && (
                  <button className="btn-primary"
                    disabled={readOnly || busy}
                    onClick={() => act(async () => {
                      await outreach.sendAnswer(r.id);
                      return "Answer sent.";
                    })}>Approve &amp; send answer</button>
                )}
                <input type="datetime-local" className="input"
                  style={{ width: "auto" }} value={meetingAt}
                  onChange={(e) => setMeetingAt(e.target.value)} />
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.bookMeeting({
                      title: `Call with ${r.person_name || r.from_email}`,
                      person_id: r.person_id,
                      company_id: r.company_id,
                      starts_at: new Date(meetingAt).toISOString(),
                    });
                    return "Meeting booked — see Calendar.";
                  })}>Book meeting</button>
              </div>
            )}
            {r.classification === "opt_out" && (
              <div className="mt-1 text-xs text-red-600">
                Opted out — suppressed immediately, pending steps
                cancelled.
              </div>
            )}
          </div>
        ))}
      </section>
    </div>
  );
}

function InboundTab({ leads, busy, readOnly, act }: {
  leads: InboundLead[]; busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [token, setToken] = useState("");
  return (
    <div>
      <div className="card mb-4">
        <h2 className="section-title">Website form webhook</h2>
        <p className="text-sm text-gray-500">
          Your website form POSTs JSON (name, email, company, message)
          to <code>/outreach/inbound</code> on this computer with
          header <code>X-LocalBotz-Token</code>. Leads appear here.
          The endpoint only works while LocalBotz is running and
          reachable from your form backend.
        </p>
        <button className="btn-ghost mt-2" disabled={readOnly || busy}
          onClick={() => act(async () => {
            const r = await outreach.inboundToken();
            setToken(r.token);
            return r.note;
          })}>Generate inbound token</button>
        {token && (
          <div className="mt-2 break-all rounded bg-gray-50 p-2 text-sm dark:bg-slate-800">
            {token}
          </div>
        )}
      </div>
      {leads.length === 0 && (
        <p className="text-sm text-gray-500">No inbound leads yet.</p>
      )}
      {leads.map((lead) => (
        <div key={lead.id} className="card mb-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <strong>{lead.name || lead.email}</strong>
            <span>{lead.company}</span> {badge(lead.status)}
            <span className="text-gray-500">
              {lead.source} ·{" "}
              {new Date(lead.created_at).toLocaleString()}
            </span>
          </div>
          <div className="text-sm">{lead.email} {lead.phone}</div>
          <p className="whitespace-pre-wrap text-sm">{lead.message}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {(["contacted", "qualified", "won", "lost"] as const).map(
              (status) => (
                <button key={status} className="btn-ghost"
                  disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.updateInbound(lead.id, status);
                    return `Lead marked ${status}.`;
                  })}>{status}</button>
              ))}
            <button className="btn-primary" disabled={readOnly || busy}
              onClick={() => act(async () => {
                const r = await outreach.inboundToCompany(lead.id);
                return r.added
                  ? "Added to People & Companies."
                  : "Already in People & Companies.";
              })}>Add to companies</button>
          </div>
        </div>
      ))}
    </div>
  );
}

function PeopleTab({ companies, people, busy, readOnly, act }: {
  companies: Company[]; people: Person[];
  busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [category, setCategory] = useState("dentist");
  const [city, setCity] = useState("");
  const [limit, setLimit] = useState(50);
  const [csv, setCsv] = useState("");
  const [paid, setPaid] = useState(
    { provider: "apollo", count: 100, quote: "" });
  const [selected, setSelected] = useState<Company | null>(null);
  const [newPerson, setNewPerson] = useState(
    { name: "", role: "", email: "" });

  const openCompany = async (id: string) => {
    try {
      const r = await outreach.company(id);
      setSelected(r.company);
    } catch {
      setSelected(companies.find((c) => c.id === id) ?? null);
    }
  };

  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Find companies — free</h2>
        <p className="text-sm text-gray-500">
          OpenStreetMap search by category and city. No cost, no key.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="input" style={{ width: "auto" }}
            placeholder="Category (dentist, plumber…)" value={category}
            onChange={(e) => setCategory(e.target.value)} />
          <input className="input" style={{ width: "auto" }}
            placeholder="City" value={city}
            onChange={(e) => setCity(e.target.value)} />
          <input className="input" style={{ width: 90 }} type="number"
            value={limit}
            onChange={(e) => setLimit(Number(e.target.value))} />
          <button className="btn-primary" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await outreach.discover(category, city, limit);
              return `Found ${r.found} on OpenStreetMap, added ` +
                `${r.added}, ${r.duplicates} duplicates skipped. Cost: free.`;
            })}>Search OpenStreetMap</button>
        </div>
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">
            Import CSV instead
          </summary>
          <textarea className="input mt-2" rows={5} value={csv}
            placeholder={"company,category,city,website,person,role,person email\nAcme Plumbing,plumber,Dallas,acme.example,Tom Reed,Owner,tom@acme.example"}
            onChange={(e) => setCsv(e.target.value)} />
          <button className="btn-ghost mt-2" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await outreach.importCsv(csv);
              setCsv("");
              return `Imported ${r.added} companies ` +
                `(${r.duplicates} duplicates), ${r.people_added} people.`;
            })}>Import CSV</button>
        </details>
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">
            Paid lead source — placeholder, not connected yet
          </summary>
          <p className="mt-2 text-sm text-amber-800 dark:text-amber-300">
            Placeholder: no paid provider is connected in this version, so
            nothing here can be bought, run or charged. The cost below is
            only a rough estimate for planning. To use a paid provider
            today, export a CSV from the provider and use “Import CSV
            instead” above.
          </p>
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <select className="input" style={{ width: "auto" }}
              value={paid.provider}
              onChange={(e) => setPaid(
                { ...paid, provider: e.target.value, quote: "" })}>
              <option value="apollo">Apollo.io</option>
              <option value="hunter">Hunter.io</option>
              <option value="zoominfo">ZoomInfo</option>
            </select>
            <input className="input" style={{ width: 100 }}
              type="number" value={paid.count}
              onChange={(e) => setPaid(
                { ...paid, count: Number(e.target.value), quote: "" })} />
            <button className="btn-ghost" disabled={busy}
              onClick={() => act(async () => {
                const q = await outreach.paidQuote(
                  paid.provider, paid.count);
                setPaid({ ...paid, quote:
                  `${q.label}: ${q.count} records ≈ ` +
                  `${q.currency} ${q.estimated_cost}. ${q.note}` });
                return "Estimate only — this placeholder cannot run or charge anything.";
              })}>Show estimated cost</button>
          </div>
          {paid.quote && <p className="mt-2 text-sm">{paid.quote}</p>}
        </details>
      </section>

      <section>
        <h2 className="section-title">
          Companies ({companies.length})
        </h2>
        {companies.map((c) => (
          <div key={c.id} className="card mb-2">
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <button className="font-semibold underline"
                onClick={() => void openCompany(c.id)}>
                {c.name}
              </button>
              <span>{c.category} · {c.city}</span>
              {badge(c.status)}
              <span className="text-gray-500">
                {c.people_count ?? 0} people · {c.source}
              </span>
              <span className="ml-auto flex gap-2">
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    const r = await outreach.research(c.id);
                    setSelected(r.company);
                    return `Read ${r.pages_read.length} pages: ` +
                      `${r.signals.length} signals, ` +
                      `${r.decision_makers.length} decision makers. ` +
                      "Confirm signals before using them.";
                  })}>Research website</button>
                <button className="btn-ghost" disabled={readOnly || busy}
                  onClick={() => act(async () => {
                    await outreach.deleteCompany(c.id);
                    if (selected?.id === c.id) setSelected(null);
                    return "Company removed.";
                  })}>Delete</button>
              </span>
            </div>
            <div className="text-sm text-gray-500">
              {c.website} {c.phone} {c.address}
            </div>
            {(c.signals ?? []).map((s) => (
              <div key={s.type}
                className="mt-1 flex flex-wrap items-center gap-2 text-sm">
                <span>{s.confirmed === true ? "✅"
                  : s.confirmed === false ? "🚫" : "❓"} {s.label}</span>
                <span className="text-xs text-gray-500">
                  {s.evidence}
                </span>
                {s.confirmed === null && (
                  <>
                    <button className="btn-ghost"
                      disabled={readOnly || busy}
                      onClick={() => act(async () => {
                        await outreach.confirmSignal(c.id, s.type, true);
                        return "Signal confirmed — drafts can use it.";
                      })}>Confirm</button>
                    <button className="btn-ghost"
                      disabled={readOnly || busy}
                      onClick={() => act(async () => {
                        await outreach.confirmSignal(c.id, s.type, false);
                        return "Signal dismissed.";
                      })}>Not true</button>
                  </>
                )}
              </div>
            ))}
          </div>
        ))}
      </section>

      {selected && (
        <section className="card">
          <h2 className="section-title">
            {selected.name} — people
          </h2>
          {(selected.people ?? people.filter(
            (p) => p.company_id === selected.id)).map((p) => (
            <PersonRow key={p.id} person={p} busy={busy}
              readOnly={readOnly} act={act} />
          ))}
          <div className="mt-3 flex flex-wrap gap-2">
            <input className="input" style={{ width: "auto" }}
              placeholder="Name" value={newPerson.name}
              onChange={(e) => setNewPerson(
                { ...newPerson, name: e.target.value })} />
            <input className="input" style={{ width: "auto" }}
              placeholder="Role" value={newPerson.role}
              onChange={(e) => setNewPerson(
                { ...newPerson, role: e.target.value })} />
            <input className="input" style={{ width: "auto" }}
              placeholder="Email (optional)" value={newPerson.email}
              onChange={(e) => setNewPerson(
                { ...newPerson, email: e.target.value })} />
            <button className="btn-primary" disabled={readOnly || busy}
              onClick={() => act(async () => {
                await outreach.addPerson(
                  { company_id: selected.id, ...newPerson });
                setNewPerson({ name: "", role: "", email: "" });
                await openCompany(selected.id);
                return "Person added.";
              })}>Add person</button>
          </div>
        </section>
      )}

      <section>
        <h2 className="section-title">All people ({people.length})</h2>
        {people.map((p) => (
          <PersonRow key={p.id} person={p} busy={busy}
            readOnly={readOnly} act={act} showCompany />
        ))}
      </section>
    </div>
  );
}

function PersonRow({ person, busy, readOnly, act, showCompany }: {
  person: Person; busy: boolean; readOnly?: boolean; act: Act;
  showCompany?: boolean;
}) {
  return (
    <div className="card mb-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <strong>{person.name || "(no name)"}</strong>
        <span>{person.role}</span>
        {showCompany && <span>{person.company_name}</span>}
        <span>{person.email || "no email yet"}</span>
        {badge(person.email_status)}
        {person.opted_out && badge("opt_out")}
        <span className="text-xs text-gray-500">
          {person.email_source}
          {person.source_url ? ` · ${person.source_url}` : ""}
        </span>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {!person.email && (
          <button className="btn-ghost" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const r = await outreach.suggestEmail(person.id);
              return `Suggested ${r.suggested} (${r.pattern}). ` +
                "It is a guess — verify before sending.";
            })}>Suggest email from pattern</button>
        )}
        {person.email && person.email_status !== "verified" && (
          <>
            <button className="btn-ghost" disabled={readOnly || busy}
              onClick={() => act(async () => {
                const r = await outreach.verifyEmail(person.id);
                return `Check: ${r.status}. ${r.reason}`;
              })}>Check email</button>
            <button className="btn-ghost" disabled={readOnly || busy}
              onClick={() => act(async () => {
                await outreach.updatePerson(person.id,
                  { confirmed: true });
                return "Marked verified on your confirmation.";
              })}>I know this address — verify</button>
          </>
        )}
        <button className="btn-primary" disabled={readOnly || busy}
          onClick={() => act(async () => {
            const r = await outreach.draftSequence(person.id);
            return `${r.messages.length} drafts in the Outbound ` +
              `outbox${r.ai_used ? " (written by your model)" : ""}. ` +
              r.note;
          })}>Draft sequence</button>
      </div>
    </div>
  );
}

function CalendarTab({ events }: { events: CalendarEvent[] }) {
  const byDay = new Map<string, CalendarEvent[]>();
  for (const event of events) {
    const day = new Date(event.starts_at).toLocaleDateString();
    byDay.set(day, [...(byDay.get(day) ?? []), event]);
  }
  return (
    <div>
      <h2 className="section-title">
        Scheduled sends &amp; meetings (next 30 days)
      </h2>
      {events.length === 0 && (
        <p className="text-sm text-gray-500">
          Nothing scheduled. Approved sequence steps and booked
          meetings appear here.
        </p>
      )}
      {[...byDay.entries()].map(([day, dayEvents]) => (
        <div key={day} className="card mb-2">
          <div className="font-semibold">{day}</div>
          {dayEvents.map((e) => (
            <div key={e.id}
              className="flex flex-wrap items-center gap-2 py-1 text-sm">
              <span>{e.kind === "meeting" ? "🤝" : "✉️"}</span>
              <span>
                {new Date(e.starts_at).toLocaleTimeString([], {
                  hour: "2-digit", minute: "2-digit" })}
              </span>
              <span>{e.title}</span>
              {badge(e.status)}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function NumbersTab({ numbers, act }: { numbers: Numbers; act: Act }) {
  const f = numbers.funnel;
  const stages: [string, number][] = [
    ["Found", f.found], ["People", f.people],
    ["Verified", f.verified], ["Sent", f.sent],
    ["Replies", f.replies], ["Interested", f.interested],
    ["Meetings", f.meetings],
  ];
  const max = Math.max(1, ...stages.map(([, v]) => v));
  const maxSeries = Math.max(
    1, ...numbers.series.map((d) => Math.max(d.sent, d.replies)));
  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Funnel</h2>
        {stages.map(([label, value]) => (
          <div key={label} className="mb-1 flex items-center gap-2 text-sm">
            <span style={{ width: 90 }}>{label}</span>
            <div className="h-5 rounded bg-sky-500"
              style={{ width: `${Math.max(2, (value / max) * 60)}%` }} />
            <strong>{value}</strong>
          </div>
        ))}
        <div className="mt-3 grid grid-cols-2 gap-2 text-sm md:grid-cols-4">
          <span>Verified: {f.rates.verified_of_people}% of people</span>
          <span>Replies: {f.rates.reply_of_sent}% of sent</span>
          <span>Interested: {f.rates.interested_of_replies}%</span>
          <span>Meetings: {f.rates.meeting_of_interested}%</span>
          <span>Opt-outs: {f.opt_outs}</span>
          <span>Inbound leads: {f.inbound_leads}</span>
        </div>
        <div className="mt-2 text-sm">
          Replies by type:{" "}
          {Object.entries(numbers.replies_by_class)
            .map(([k, v]) => `${k.replace("_", " ")} ${v}`).join(" · ")}
        </div>
      </section>
      <section className="card">
        <h2 className="section-title">Last 30 days (sent / replies)</h2>
        <div className="flex items-end gap-1" style={{ height: 90 }}>
          {numbers.series.map((d) => (
            <div key={d.date} className="flex flex-1 flex-col items-center"
              title={`${d.date}: ${d.sent} sent, ${d.replies} replies`}>
              <div className="flex items-end gap-px">
                <div className="w-1.5 rounded-t bg-sky-500"
                  style={{ height: Math.max(1, (d.sent / maxSeries) * 70) }} />
                <div className="w-1.5 rounded-t bg-emerald-500"
                  style={{ height: Math.max(1, (d.replies / maxSeries) * 70) }} />
              </div>
            </div>
          ))}
        </div>
      </section>
      <div className="flex flex-wrap gap-2">
        {(["companies", "people", "inbound", "messages"] as const).map(
          (kind) => (
            <button key={kind} className="btn-ghost"
              onClick={() => act(async () => {
                const r = await outreach.exportCsv(kind);
                downloadCsv(r.filename, r.csv);
                return `Exported ${r.filename}.`;
              })}>Export {kind} CSV</button>
          ))}
      </div>
    </div>
  );
}

function SetupTab({ settings, guide, busy, readOnly, act }: {
  settings: OutreachSettings; guide: LegalGuide | null;
  busy: boolean; readOnly?: boolean; act: Act;
}) {
  const [form, setForm] = useState<Record<string, unknown>>({});
  const [suppression, setSuppression] = useState<
    { id: string; email: string; domain: string; reason: string }[]>([]);
  const [suppressEmail, setSuppressEmail] = useState("");
  const value = (key: string) =>
    (form[key] ?? (settings as unknown as Record<string, unknown>)[key]
      ?? "") as string;
  const set = (key: string, v: unknown) =>
    setForm({ ...form, [key]: v });

  useEffect(() => {
    outreach.suppression()
      .then((r) => setSuppression(r.suppression))
      .catch(() => undefined);
  }, [settings]);

  return (
    <div className="space-y-4">
      <section className="card">
        <h2 className="section-title">Sender &amp; guardrails</h2>
        <p className="text-sm text-gray-500">
          Sending uses your Office Email SMTP setup (Gmail,
          Microsoft 365 or your own server — Office → Email).
          Every email carries your identity, postal address and an
          unsubscribe line.
        </p>
        <div className="mt-3 grid gap-3 md:grid-cols-2">
          {([
            ["sender_name", "Your name"],
            ["sender_company", "Your company"],
            ["sender_address", "Physical postal address (required)"],
            ["offer", "What you offer (used in drafts)"],
            ["public_base_url", "Public base URL for unsubscribe links (optional)"],
          ] as const).map(([key, label]) => (
            <label key={key}>
              <span className="label">{label}</span>
              <input className="input" value={value(key)}
                onChange={(e) => set(key, e.target.value)} />
            </label>
          ))}
          <label>
            <span className="label">Daily send limit</span>
            <input className="input" type="number"
              value={value("daily_limit")}
              onChange={(e) => set("daily_limit",
                Number(e.target.value))} />
          </label>
          <label>
            <span className="label">Office hours start</span>
            <input className="input" type="time"
              value={value("office_start")}
              onChange={(e) => set("office_start", e.target.value)} />
          </label>
          <label>
            <span className="label">Office hours end</span>
            <input className="input" type="time"
              value={value("office_end")}
              onChange={(e) => set("office_end", e.target.value)} />
          </label>
          <label>
            <span className="label">
              Email verifier (your own API key)
            </span>
            <select className="input" value={value("verifier_provider")}
              onChange={(e) => set("verifier_provider",
                e.target.value)}>
              <option value="none">None — syntax + MX only</option>
              <option value="reoon">Reoon</option>
              <option value="zerobounce">ZeroBounce</option>
            </select>
          </label>
          <label>
            <span className="label">
              Verifier API key {settings.verifier_key_set
                ? "(saved — leave blank to keep)" : ""}
            </span>
            <input className="input" type="password"
              placeholder="Stored in the secret store, never shown"
              onChange={(e) => set("verifier_api_key",
                e.target.value)} />
          </label>
        </div>
        <label className="mt-3 flex items-center gap-2 text-sm">
          <input type="checkbox"
            checked={Boolean(form.autopilot ?? settings.autopilot)}
            onChange={(e) => set("autopilot", e.target.checked)} />
          Autopilot (opt-in): auto-approve clean drafts, still under
          every guardrail
        </label>
        <label className="mt-2 block" style={{ maxWidth: 260 }}>
          <span className="label">Autopilot max per day</span>
          <input className="input" type="number"
            value={value("autopilot_max_per_day")}
            onChange={(e) => set("autopilot_max_per_day",
              Number(e.target.value))} />
        </label>
        <button className="btn-primary mt-3" disabled={readOnly || busy}
          onClick={() => act(async () => {
            await outreach.saveSettings(form);
            setForm({});
            return "Outreach settings saved.";
          })}>Save settings</button>
      </section>

      <section className="card">
        <h2 className="section-title">Suppression list</h2>
        <p className="text-sm text-gray-500">
          Opted-out addresses and domains. Sends to these are always
          blocked.
        </p>
        <div className="mt-2 flex flex-wrap gap-2">
          <input className="input" style={{ width: "auto" }}
            placeholder="email or domain" value={suppressEmail}
            onChange={(e) => setSuppressEmail(e.target.value)} />
          <button className="btn-ghost" disabled={readOnly || busy}
            onClick={() => act(async () => {
              const isEmail = suppressEmail.includes("@");
              await outreach.suppress(
                isEmail ? suppressEmail : "",
                isEmail ? "" : suppressEmail);
              setSuppressEmail("");
              const r = await outreach.suppression();
              setSuppression(r.suppression);
              return "Suppressed.";
            })}>Suppress</button>
        </div>
        {suppression.map((row) => (
          <div key={row.id}
            className="flex items-center gap-2 py-1 text-sm">
            <span>{row.email || row.domain}</span>
            <span className="text-gray-500">{row.reason}</span>
            <button className="btn-ghost" disabled={readOnly || busy}
              onClick={() => act(async () => {
                await outreach.unsuppress(row.id);
                const r = await outreach.suppression();
                setSuppression(r.suppression);
                return "Removed from suppression list.";
              })}>Remove</button>
          </div>
        ))}
      </section>

      {guide && (
        <section className="card">
          <h2 className="section-title">{guide.title}</h2>
          {guide.sections.map((section) => (
            <div key={section.heading} className="mb-3">
              <h3 className="font-semibold">{section.heading}</h3>
              <p className="text-sm">{section.body}</p>
            </div>
          ))}
          <p className="text-xs text-gray-500">{guide.note}</p>
        </section>
      )}
    </div>
  );
}
