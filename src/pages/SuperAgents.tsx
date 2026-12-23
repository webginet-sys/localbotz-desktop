import { useCallback, useEffect, useState } from "react";
import Markdown from "../components/Markdown";
import {
  superAgents, type AgentPage, type Channel, type Expertise,
  type Lesson, type LibraryDoc, type Onboarding, type Proposal,
  type SuperAgentsOverview, type TeamMessage,
} from "../lib/superAgents";

/** Super-Agents — onboarding journeys, expertise + lessons learned,
 * channel speak-up rules (Discord/Slack/Telegram/WhatsApp/LINE/
 * Feishu official bots), morning brief, proactive proposals,
 * co-written Pages, cited Resource Library, iterative/debate teams.
 * Original Webginet Team implementation. Bot tokens go straight to
 * the sidecar secret store and are never shown again. */

const TABS = [
  { id: "onboarding", label: "Onboarding" },
  { id: "expertise", label: "Expertise & lessons" },
  { id: "channels", label: "Channels" },
  { id: "brief", label: "Brief & proactive" },
  { id: "pages", label: "Pages" },
  { id: "library", label: "Resource Library" },
  { id: "team", label: "Team modes" },
] as const;
type Tab = (typeof TABS)[number]["id"];

const lines = (text: string) =>
  text.split("\n").map((t) => t.trim()).filter(Boolean)
    .map((title) => ({ title }));

export default function SuperAgents(
  { readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<Tab>("onboarding");
  const [overview, setOverview] =
    useState<SuperAgentsOverview | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    setOverview(await superAgents.overview());
  }, []);
  useEffect(() => {
    void refresh().catch((e) => setError((e as Error).message));
  }, [refresh]);

  const act = async (label: string, fn: () => Promise<unknown>,
                     done = "") => {
    setBusy(label); setError("");
    try {
      await fn();
      if (done) setNotice(done);
      await refresh().catch(() => undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  return (
    <div>
      <h1 className="page-title">Super-Agents</h1>
      <p className="page-sub">
        Employees that onboard properly, learn from corrections,
        know when to speak in your channels, brief you each morning
        and volunteer for unassigned work — with your approval.
        {overview && ` ${overview.pending_lessons} lesson(s) and
        ${overview.pending_proposals} proposal(s) waiting.`}
      </p>
      <div className="mt-4 flex flex-wrap gap-1">
        {TABS.map((t) => (
          <button key={t.id}
            className={tab === t.id ? "btn-primary" : "btn-ghost"}
            onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
      </div>
      {notice && <div className="card mt-4 border-emerald-300">
        {notice}</div>}
      {error && <div className="card mt-4 border-red-300">
        {error}</div>}
      {tab === "onboarding" && (
        <OnboardingTab overview={overview} readOnly={readOnly}
          busy={busy} act={act} />)}
      {tab === "expertise" && (
        <ExpertiseTab readOnly={readOnly} busy={busy} act={act} />)}
      {tab === "channels" && (
        <ChannelsTab overview={overview} readOnly={readOnly}
          busy={busy} act={act} />)}
      {tab === "brief" && (
        <BriefTab overview={overview} readOnly={readOnly}
          busy={busy} act={act} />)}
      {tab === "pages" && (
        <PagesTab readOnly={readOnly} busy={busy} act={act} />)}
      {tab === "library" && (
        <LibraryTab readOnly={readOnly} busy={busy} act={act} />)}
      {tab === "team" && (
        <TeamTab readOnly={readOnly} busy={busy} act={act} />)}
    </div>
  );
}

type Act = (label: string, fn: () => Promise<unknown>,
            done?: string) => Promise<void>;

function OnboardingTab({ overview, readOnly, busy, act }: {
  overview: SuperAgentsOverview | null; readOnly: boolean;
  busy: string; act: Act;
}) {
  const [handle, setHandle] = useState("");
  const [sourceTitle, setSourceTitle] = useState("Team handbook");
  const [sourceKind, setSourceKind] = useState("document");
  const [sourceText, setSourceText] = useState("");
  const [journey, setJourney] = useState<Onboarding | null>(null);
  const existing = overview?.onboarding ?? [];
  const shown = journey ?? existing[0] ?? null;
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Start an onboarding journey</h2>
        <p className="text-sm opacity-80">
          Day 1 the employee reads the sources you select and drafts
          an introduction; Week 1 it suggests a first task. Paste a
          document, team note or history file below.
        </p>
        <div className="mt-3 grid gap-2">
          <input className="input" placeholder="@handle (e.g. maya)"
            value={handle} onChange={(e) => setHandle(e.target.value)} />
          <div className="flex gap-2">
            <select className="input" value={sourceKind}
              onChange={(e) => setSourceKind(e.target.value)}>
              <option value="document">Document</option>
              <option value="team">Team notes</option>
              <option value="history">History</option>
            </select>
            <input className="input" placeholder="Source title"
              value={sourceTitle}
              onChange={(e) => setSourceTitle(e.target.value)} />
          </div>
          <textarea className="input" rows={7}
            placeholder="Paste the source text the employee should read…"
            value={sourceText}
            onChange={(e) => setSourceText(e.target.value)} />
          <button className="btn-primary"
            disabled={readOnly || busy !== "" || !handle.trim()}
            onClick={() => void act("onboard", async () => {
              setJourney(await superAgents.startOnboarding(
                handle.trim(),
                sourceText.trim() ? [{ kind: sourceKind,
                  title: sourceTitle, content: sourceText }] : []));
            }, "Onboarding journey started.")}>
            Start Day 1</button>
        </div>
        {existing.length > 0 && (
          <div className="mt-4 text-sm">
            <h3 className="font-semibold">Journeys</h3>
            {existing.map((j) => (
              <button key={j.handle} className="btn-ghost mt-1 mr-1"
                onClick={() => setJourney(j)}>
                @{j.handle} — {j.progress.percent}%</button>
            ))}
          </div>)}
      </div>
      <div className="card">
        {shown ? (<>
          <h2 className="font-semibold">
            @{shown.handle} — {shown.employee.role}</h2>
          <p className="text-sm opacity-80">
            Progress {shown.progress.done}/{shown.progress.total}
            {" "}({shown.progress.percent}%) · read{" "}
            {shown.sources.length} source(s)
            {shown.keywords.length > 0 &&
              <> · topics: {shown.keywords.join(", ")}</>}
          </p>
          <div className="mt-3 grid gap-1">
            {shown.steps.map((step) => (
              <label key={step.id} className="flex gap-2 text-sm">
                <input type="checkbox" checked={step.done}
                  disabled={readOnly}
                  onChange={(e) => void act("step", async () => {
                    setJourney(await superAgents.completeStep(
                      shown.handle, step.id, e.target.checked));
                  })} />
                <span><strong>{step.when}:</strong> {step.label}</span>
              </label>
            ))}
          </div>
          <h3 className="mt-4 font-semibold">
            Introduction draft ({shown.intro_source})</h3>
          <p className="text-sm">{shown.intro_draft}</p>
          <h3 className="mt-3 font-semibold">
            Week 1 first-task suggestion</h3>
          <p className="text-sm">{shown.first_task_suggestion}</p>
        </>) : <p className="text-sm opacity-80">
          No journey yet — start one on the left.</p>}
      </div>
    </div>
  );
}

function ExpertiseTab({ readOnly, busy, act }: {
  readOnly: boolean; busy: string; act: Act;
}) {
  const [handle, setHandle] = useState("");
  const [area, setArea] = useState("writing");
  const [outcome, setOutcome] = useState("accepted");
  const [correction, setCorrection] = useState("");
  const [expertise, setExpertise] = useState<Expertise | null>(null);
  const [lessons, setLessons] = useState<Lesson[]>([]);
  const loadLessons = useCallback(async () => {
    setLessons((await superAgents.lessons()).lessons);
  }, []);
  useEffect(() => { void loadLessons().catch(() => undefined); },
            [loadLessons]);
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Record reviewed work</h2>
        <p className="text-sm opacity-80">
          Accepted / corrected / rejected work builds a per-area
          expertise score (recent work counts most; 90-day decay).
          Corrections become lessons for your review — only approved
          lessons enter the employee's prompt.
        </p>
        <div className="mt-3 grid gap-2">
          <input className="input" placeholder="@handle"
            value={handle} onChange={(e) => setHandle(e.target.value)} />
          <div className="flex gap-2">
            <input className="input" placeholder="Skill area"
              value={area} onChange={(e) => setArea(e.target.value)} />
            <select className="input" value={outcome}
              onChange={(e) => setOutcome(e.target.value)}>
              <option value="accepted">Accepted</option>
              <option value="corrected">Corrected</option>
              <option value="rejected">Rejected</option>
            </select>
          </div>
          <textarea className="input" rows={3}
            placeholder="Correction / lesson (for corrected or rejected work)"
            value={correction}
            onChange={(e) => setCorrection(e.target.value)} />
          <div className="flex gap-2">
            <button className="btn-primary"
              disabled={readOnly || busy !== "" || !handle.trim()}
              onClick={() => void act("event", async () => {
                const r = await superAgents.recordWorkEvent({
                  handle: handle.trim(), skill_area: area, outcome,
                  correction });
                setExpertise(r.expertise);
                await loadLessons();
              }, "Work recorded.")}>Record</button>
            <button className="btn-ghost" disabled={!handle.trim()}
              onClick={() => void act("expertise", async () => {
                setExpertise(await superAgents.expertise(
                  handle.trim()));
              })}>View expertise</button>
          </div>
        </div>
        {expertise && (
          <div className="mt-4 text-sm">
            <h3 className="font-semibold">
              @{expertise.handle} — overall {expertise.overall}</h3>
            {Object.entries(expertise.areas).map(([name, a]) => (
              <div key={name} className="mt-2">
                <div className="flex justify-between">
                  <span>{name}</span>
                  <span>{a.score} · ✓{a.accepted} ✎{a.corrected}
                    {" "}✗{a.rejected}</span>
                </div>
                <div className="h-2 rounded bg-slate-200 dark:bg-slate-700">
                  <div className="h-2 rounded bg-emerald-500"
                    style={{ width: `${a.score}%` }} />
                </div>
              </div>
            ))}
          </div>)}
      </div>
      <div className="card">
        <h2 className="font-semibold">Lessons review queue</h2>
        {lessons.length === 0 && <p className="text-sm opacity-80">
          No lessons yet. Record corrected work with a correction.</p>}
        {lessons.map((lesson) => (
          <div key={lesson.id} className="mt-3 border-t pt-2 text-sm">
            <p><strong>@{lesson.handle}</strong> · {lesson.skill_area}
              {" "}· <em>{lesson.status}</em></p>
            <p>{lesson.text}</p>
            {lesson.status === "pending" && (
              <div className="mt-1 flex gap-2">
                <button className="btn-primary" disabled={readOnly}
                  onClick={() => void act("lesson", async () => {
                    await superAgents.reviewLesson(
                      lesson.id, "approved");
                    await loadLessons();
                  }, "Lesson approved — now in the prompt.")}>
                  Approve</button>
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => void act("lesson", async () => {
                    await superAgents.reviewLesson(
                      lesson.id, "rejected");
                    await loadLessons();
                  })}>Reject</button>
              </div>)}
          </div>
        ))}
      </div>
    </div>
  );
}

function ChannelsTab({ overview, readOnly, busy, act }: {
  overview: SuperAgentsOverview | null; readOnly: boolean;
  busy: string; act: Act;
}) {
  const platforms = overview?.platforms ?? {};
  const [form, setForm] = useState({
    platform: "slack", name: "", agent_handle: "",
    external_channel_id: "", phone_number_id: "",
    bot_token: "", signing_secret: "", webhook_secret: "",
    keywords: "", quiet_start: "", quiet_end: "",
    mention_only: true, can_reply: true, threshold: "0.5",
  });
  const set = (k: string, v: string | boolean) =>
    setForm((f) => ({ ...f, [k]: v }));
  const info = platforms[form.platform];
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Connect a channel bot</h2>
        <p className="text-sm opacity-80">
          Create your own bot app with the platform, then paste its
          official token here. Tokens go to the secret store and are
          never shown again. Webhooks must reach this computer (your
          own relay/tunnel) — signature checks run on every event.
        </p>
        <div className="mt-3 grid gap-2">
          <select className="input" value={form.platform}
            onChange={(e) => set("platform", e.target.value)}>
            {Object.entries(platforms).map(([id, p]) => (
              <option key={id} value={id}>{p.label}</option>))}
          </select>
          {info && <p className="text-xs opacity-80">
            {info.token_hint}.{" "}
            <a className="underline" href={info.docs}
              target="_blank" rel="noreferrer">Platform docs</a>
            <br />{info.signature}</p>}
          <input className="input" placeholder="Channel name"
            value={form.name}
            onChange={(e) => set("name", e.target.value)} />
          <input className="input" placeholder="Agent @handle"
            value={form.agent_handle}
            onChange={(e) => set("agent_handle", e.target.value)} />
          <input className="input"
            placeholder="External channel / chat ID (optional)"
            value={form.external_channel_id}
            onChange={(e) =>
              set("external_channel_id", e.target.value)} />
          {form.platform === "whatsapp" && (
            <input className="input" placeholder="Phone number ID"
              value={form.phone_number_id}
              onChange={(e) =>
                set("phone_number_id", e.target.value)} />)}
          <input className="input" type="password"
            placeholder="Bot token (stored in secret store)"
            value={form.bot_token}
            onChange={(e) => set("bot_token", e.target.value)} />
          <input className="input" type="password"
            placeholder="Signing / app / channel secret (optional)"
            value={form.signing_secret}
            onChange={(e) => set("signing_secret", e.target.value)} />
          <input className="input" type="password"
            placeholder="Webhook secret / verification token (optional)"
            value={form.webhook_secret}
            onChange={(e) => set("webhook_secret", e.target.value)} />
          <h3 className="font-semibold">Speak-up rules</h3>
          <label className="flex gap-2 text-sm">
            <input type="checkbox" checked={form.mention_only}
              onChange={(e) => set("mention_only", e.target.checked)} />
            Mention-only (stay quiet unless mentioned or a keyword hits)
          </label>
          <input className="input"
            placeholder="Keywords, comma separated"
            value={form.keywords}
            onChange={(e) => set("keywords", e.target.value)} />
          <div className="flex gap-2">
            <input className="input" placeholder="Quiet from HH:MM"
              value={form.quiet_start}
              onChange={(e) => set("quiet_start", e.target.value)} />
            <input className="input" placeholder="Quiet until HH:MM"
              value={form.quiet_end}
              onChange={(e) => set("quiet_end", e.target.value)} />
            <input className="input"
              placeholder="Confidence threshold 0–1"
              value={form.threshold}
              onChange={(e) => set("threshold", e.target.value)} />
          </div>
          <label className="flex gap-2 text-sm">
            <input type="checkbox" checked={form.can_reply}
              onChange={(e) => set("can_reply", e.target.checked)} />
            Agent may reply in this channel
          </label>
          <button className="btn-primary"
            disabled={readOnly || busy !== ""}
            onClick={() => void act("channel", async () => {
              await superAgents.saveChannel({
                platform: form.platform, name: form.name,
                agent_handle: form.agent_handle,
                external_channel_id: form.external_channel_id,
                phone_number_id: form.phone_number_id,
                bot_token: form.bot_token,
                signing_secret: form.signing_secret,
                webhook_secret: form.webhook_secret,
                permissions: { can_reply: form.can_reply },
                rules: {
                  mention_only: form.mention_only,
                  keywords: form.keywords.split(",")
                    .map((k) => k.trim()).filter(Boolean),
                  quiet_hours: { start: form.quiet_start,
                                 end: form.quiet_end },
                  confidence_threshold:
                    parseFloat(form.threshold) || 0.5,
                },
              });
              setForm((f) => ({ ...f, bot_token: "",
                signing_secret: "", webhook_secret: "" }));
            }, "Channel saved. Token is in the secret store.")}>
            Save channel</button>
        </div>
      </div>
      <div className="card">
        <h2 className="font-semibold">Connected channels</h2>
        {(overview?.channels ?? []).length === 0 &&
          <p className="text-sm opacity-80">None yet.</p>}
        {(overview?.channels ?? []).map((c: Channel) => (
          <div key={c.id} className="mt-3 border-t pt-2 text-sm">
            <p><strong>{c.name}</strong> · {c.platform_label}
              {c.agent_handle && <> · @{c.agent_handle}</>}
              {" "}· token {c.has_secret.bot_token ? "stored ✓"
                : "missing"}</p>
            <p className="opacity-80">
              {c.rules.mention_only ? "Mention-only" : "Open replies"}
              {c.rules.keywords.length > 0 &&
                <> · keywords: {c.rules.keywords.join(", ")}</>}
              {c.rules.quiet_hours.start &&
                <> · quiet {c.rules.quiet_hours.start}–
                {c.rules.quiet_hours.end}</>}
              {" "}· reply {c.permissions.can_reply ? "allowed"
                : "off"}</p>
            <p className="text-xs opacity-70">{c.signature_note}</p>
            <button className="btn-ghost mt-1" disabled={readOnly}
              onClick={() => void act("channel-del", async () => {
                await superAgents.deleteChannel(c.id);
              }, "Channel removed. Revoke its bot token too.")}>
              Remove</button>
          </div>
        ))}
      </div>
    </div>
  );
}

function BriefTab({ overview, readOnly, busy, act }: {
  overview: SuperAgentsOverview | null; readOnly: boolean;
  busy: string; act: Act;
}) {
  const [tasks, setTasks] = useState("");
  const [meetings, setMeetings] = useState("");
  const [reminders, setReminders] = useState("");
  const [feed, setFeed] = useState("");
  const [brief, setBrief] = useState("");
  const [unassigned, setUnassigned] = useState("");
  const [agentsText, setAgentsText] = useState("maya: marketing, seo");
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const loadProposals = useCallback(async () => {
    setProposals((await superAgents.proposals()).proposals);
  }, []);
  useEffect(() => { void loadProposals().catch(() => undefined); },
            [loadProposals]);
  const settings = overview?.settings;
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Morning brief</h2>
        <p className="text-sm opacity-80">
          One item per line. A hub model drafts it when available;
          otherwise you get the plain template — nothing invented.
        </p>
        <div className="mt-3 grid gap-2">
          <textarea className="input" rows={3} placeholder="Tasks"
            value={tasks} onChange={(e) => setTasks(e.target.value)} />
          <textarea className="input" rows={2} placeholder="Meetings"
            value={meetings}
            onChange={(e) => setMeetings(e.target.value)} />
          <textarea className="input" rows={2} placeholder="Reminders"
            value={reminders}
            onChange={(e) => setReminders(e.target.value)} />
          <textarea className="input" rows={2}
            placeholder="Feed highlights"
            value={feed} onChange={(e) => setFeed(e.target.value)} />
          <button className="btn-primary" disabled={busy !== ""}
            onClick={() => void act("brief", async () => {
              const r = await superAgents.brief({
                tasks: lines(tasks), meetings: lines(meetings),
                reminders: lines(reminders), feed: lines(feed) });
              setBrief(r.brief.text);
            })}>Generate brief</button>
        </div>
        {brief && <div className="mt-3 text-sm">
          <Markdown text={brief} /></div>}
      </div>
      <div className="card">
        <h2 className="font-semibold">Proactive agent</h2>
        <p className="text-sm opacity-80">
          Paste unassigned tasks (board / inbox / issues), one per
          line. Agents are matched by expertise and skills and
          <strong> propose</strong> taking them — nothing is assigned
          without your approval
          {settings?.auto_assign_opt_in
            ? " (auto-assign opt-in is ON)" : ""}. Parallel limit:{" "}
          {settings?.parallel_limit ?? 3} per agent.
        </p>
        <div className="mt-3 grid gap-2">
          <textarea className="input" rows={4}
            placeholder={"Marketing plan for launch\nSEO audit of pricing page"}
            value={unassigned}
            onChange={(e) => setUnassigned(e.target.value)} />
          <input className="input"
            placeholder="Agents: handle: skill, skill (one per line in brief box)"
            value={agentsText}
            onChange={(e) => setAgentsText(e.target.value)} />
          <div className="flex flex-wrap gap-2">
            <button className="btn-primary"
              disabled={readOnly || busy !== ""}
              onClick={() => void act("scan", async () => {
                const agents = agentsText.split("\n")
                  .map((row) => {
                    const [handle, skills] = row.split(":");
                    return { handle: (handle || "").trim(),
                      skills: (skills || "").split(",")
                        .map((s) => s.trim()).filter(Boolean),
                      active_tasks: 0 };
                  }).filter((a) => a.handle);
                await superAgents.scanProactive(
                  lines(unassigned).map((t, i) =>
                    ({ id: `task-${i + 1}`, title: t.title })),
                  agents);
                await loadProposals();
              }, "Scan done — review the proposals.")}>
              Scan unassigned tasks</button>
            <label className="flex items-center gap-2 text-sm">
              <input type="checkbox" disabled={readOnly}
                checked={Boolean(settings?.auto_assign_opt_in)}
                onChange={(e) => void act("settings", async () => {
                  await superAgents.updateSettings(
                    { auto_assign_opt_in: e.target.checked });
                })} />
              Auto-assign opt-in
            </label>
          </div>
        </div>
        {proposals.map((p) => (
          <div key={p.id} className="mt-3 border-t pt-2 text-sm">
            <p><strong>@{p.agent_handle}</strong> wants: {p.task_title}
              {" "}· <em>{p.status}</em></p>
            <p className="opacity-80">{p.reason}</p>
            {p.status === "pending" && (
              <div className="mt-1 flex gap-2">
                <button className="btn-primary" disabled={readOnly}
                  onClick={() => void act("proposal", async () => {
                    await superAgents.decideProposal(p.id, "approved");
                    await loadProposals();
                  }, "Approved — assign it on your board.")}>
                  Approve</button>
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => void act("proposal", async () => {
                    await superAgents.decideProposal(p.id, "rejected");
                    await loadProposals();
                  })}>Reject</button>
              </div>)}
          </div>
        ))}
      </div>
    </div>
  );
}

function PagesTab({ readOnly, busy, act }: {
  readOnly: boolean; busy: string; act: Act;
}) {
  const [pages, setPages] = useState<AgentPage[]>([]);
  const [selected, setSelected] = useState<AgentPage | null>(null);
  const [title, setTitle] = useState("");
  const [markdown, setMarkdown] = useState(
    "## Goal\n\nWhat we are building.\n\n## Plan\n\nFirst steps.");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [versions, setVersions] = useState<
    { version: number; at: string; note: string }[]>([]);
  const [diff, setDiff] = useState("");
  const load = useCallback(async () => {
    const r = await superAgents.pages();
    setPages(r.pages);
    if (r.pages.length && !selected) setSelected(r.pages[0]);
  }, [selected]);
  useEffect(() => { void load().catch(() => undefined); }, [load]);
  const page = selected;
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Pages</h2>
        <p className="text-sm opacity-80">
          Long Markdown documents co-written with agents. Agent edits
          arrive as proposals you accept or reject; every change is
          versioned with diff + restore.
        </p>
        <div className="mt-3 grid gap-2">
          <input className="input" placeholder="Page title"
            value={title} onChange={(e) => setTitle(e.target.value)} />
          <textarea className="input" rows={6} value={markdown}
            onChange={(e) => setMarkdown(e.target.value)} />
          <button className="btn-primary"
            disabled={readOnly || busy !== "" || !title.trim()}
            onClick={() => void act("page", async () => {
              const r = await superAgents.createPage(title, markdown);
              setSelected(r.page);
              await load();
            }, "Page created.")}>Create page</button>
        </div>
        <div className="mt-3 flex flex-wrap gap-1">
          {pages.map((p) => (
            <button key={p.id} className="btn-ghost"
              onClick={() => { setSelected(p); setDiff(""); }}>
              {p.title} (v{p.version_count})</button>
          ))}
        </div>
        {page && (
          <div className="mt-4">
            <button className="btn-ghost"
              onClick={() => void act("versions", async () => {
                setVersions(
                  (await superAgents.pageVersions(page.id)).versions);
              })}>Version history</button>
            {versions.map((v) => (
              <div key={v.version}
                className="mt-1 flex items-center gap-2 text-sm">
                <span>v{v.version} · {v.note} · {v.at}</span>
                <button className="btn-ghost"
                  onClick={() => void act("diff", async () => {
                    setDiff((await superAgents.pageDiff(
                      page.id, v.version)).diff);
                  })}>Diff to current</button>
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => void act("restore", async () => {
                    setSelected((await superAgents.restorePage(
                      page.id, v.version)).page);
                  }, `Restored version ${v.version}.`)}>
                  Restore</button>
              </div>
            ))}
            {diff && <pre className="mt-2 overflow-auto text-xs">
              {diff}</pre>}
          </div>)}
      </div>
      <div className="card">
        {page ? (<>
          <h2 className="font-semibold">{page.title}</h2>
          {page.sections.map((section) => (
            <div key={section.id} className="mt-3 border-t pt-2">
              <h3 className="font-semibold">{section.heading}</h3>
              <div className="text-sm">
                <Markdown text={section.body} /></div>
              <textarea className="input mt-2" rows={3}
                placeholder="Propose an agent edit to this section…"
                value={drafts[section.id] ?? ""}
                onChange={(e) => setDrafts((d) =>
                  ({ ...d, [section.id]: e.target.value }))} />
              <div className="mt-1 flex gap-2">
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => void act("propose", async () => {
                    await superAgents.proposeEdit(
                      page.id, section.id,
                      drafts[section.id] ?? "", "maya",
                      "Proposed from Super-Agents");
                    await load();
                    const r = await superAgents.pages();
                    setSelected(r.pages.find(
                      (p) => p.id === page.id) ?? page);
                  }, "Edit proposed — review it below.")}>
                  Propose agent edit</button>
                <button className="btn-ghost" disabled={readOnly}
                  onClick={() => void act("section", async () => {
                    setSelected((await superAgents.updateSection(
                      page.id, section.id,
                      drafts[section.id] ?? section.body)).page);
                  }, "Section saved as a new version.")}>
                  Save directly</button>
              </div>
            </div>
          ))}
          {page.proposals.filter((p) => p.status === "pending")
            .map((p) => (
              <div key={p.id} className="mt-3 border-t pt-2 text-sm">
                <p><strong>Agent edit</strong> to {p.heading}
                  {p.agent_handle && <> by @{p.agent_handle}</>}</p>
                <pre className="overflow-auto text-xs">{p.diff}</pre>
                <div className="mt-1 flex gap-2">
                  <button className="btn-primary" disabled={readOnly}
                    onClick={() => void act("decide", async () => {
                      setSelected((await superAgents.decideEdit(
                        page.id, p.id, "accepted")).page);
                    }, "Edit accepted.")}>Accept</button>
                  <button className="btn-ghost" disabled={readOnly}
                    onClick={() => void act("decide", async () => {
                      setSelected((await superAgents.decideEdit(
                        page.id, p.id, "rejected")).page);
                    })}>Reject</button>
                </div>
              </div>
            ))}
        </>) : <p className="text-sm opacity-80">
          Create or pick a page.</p>}
      </div>
    </div>
  );
}

function LibraryTab({ readOnly, busy, act }: {
  readOnly: boolean; busy: string; act: Act;
}) {
  const [docs, setDocs] = useState<LibraryDoc[]>([]);
  const [title, setTitle] = useState("");
  const [kind, setKind] = useState("document");
  const [content, setContent] = useState("");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [citations, setCitations] = useState<
    { title: string; chunk_id: string; excerpt: string;
      score: number }[]>([]);
  const load = useCallback(async () => {
    setDocs((await superAgents.library()).documents);
  }, []);
  useEffect(() => { void load().catch(() => undefined); }, [load]);
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Resource Library</h2>
        <p className="text-sm opacity-80">
          Documents, image captions/OCR and drafts, chunked and
          searched locally. Answers cite their sources.
        </p>
        <div className="mt-3 grid gap-2">
          <div className="flex gap-2">
            <input className="input" placeholder="Title"
              value={title}
              onChange={(e) => setTitle(e.target.value)} />
            <select className="input" value={kind}
              onChange={(e) => setKind(e.target.value)}>
              <option value="document">Document</option>
              <option value="image">Image caption</option>
              <option value="draft">Draft</option>
            </select>
          </div>
          <textarea className="input" rows={6}
            placeholder="Paste text (for images: caption or OCR text)"
            value={content}
            onChange={(e) => setContent(e.target.value)} />
          <button className="btn-primary"
            disabled={readOnly || busy !== "" || !content.trim()}
            onClick={() => void act("library", async () => {
              await superAgents.addLibraryDoc(title, content, kind);
              setContent(""); setTitle("");
              await load();
            }, "Added to the library.")}>Add to library</button>
        </div>
        {docs.map((d) => (
          <div key={d.id}
            className="mt-2 flex items-center gap-2 text-sm">
            <span>{d.title} · {d.kind} · {d.chunks} chunk(s)</span>
            <button className="btn-ghost" disabled={readOnly}
              onClick={() => void act("library-del", async () => {
                await superAgents.deleteLibraryDoc(d.id);
                await load();
              })}>Delete</button>
          </div>
        ))}
      </div>
      <div className="card">
        <h2 className="font-semibold">Ask the library</h2>
        <div className="mt-3 grid gap-2">
          <input className="input" placeholder="Your question"
            value={question}
            onChange={(e) => setQuestion(e.target.value)} />
          <button className="btn-primary"
            disabled={busy !== "" || !question.trim()}
            onClick={() => void act("ask", async () => {
              const r = await superAgents.libraryAsk(question);
              setAnswer(r.answer);
              setCitations(r.citations);
            })}>Ask</button>
        </div>
        {answer && <div className="mt-3 text-sm">
          <Markdown text={answer} /></div>}
        {citations.map((c, i) => (
          <div key={`${c.title}-${c.chunk_id}`}
            className="mt-2 border-t pt-2 text-xs">
            <p><strong>[{i + 1}] {c.title}</strong> ({c.chunk_id},
              score {c.score})</p>
            <p className="opacity-80">{c.excerpt}</p>
          </div>
        ))}
      </div>
    </div>
  );
}

function TeamTab({ readOnly, busy, act }: {
  readOnly: boolean; busy: string; act: Act;
}) {
  const [mode, setMode] = useState("iterative");
  const [prompt, setPrompt] = useState("");
  const [rounds, setRounds] = useState("2");
  const [agentsText, setAgentsText] = useState(
    "Ada: Lead\nBen: Critic\nKim: Judge");
  const [messages, setMessages] = useState<TeamMessage[]>([]);
  return (
    <div className="mt-4 grid gap-4 lg:grid-cols-2">
      <div className="card">
        <h2 className="font-semibold">Agent team modes</h2>
        <p className="text-sm opacity-80">
          Sequential and parallel, plus the new iterative
          (draft → critique → revise) and debate (positions →
          rebuttals → judgement) modes. Team Chat keeps review /
          relay / commander.
        </p>
        <div className="mt-3 grid gap-2">
          <div className="flex gap-2">
            <select className="input" value={mode}
              onChange={(e) => setMode(e.target.value)}>
              <option value="sequential">Sequential</option>
              <option value="parallel">Parallel</option>
              <option value="iterative">Iterative</option>
              <option value="debate">Debate</option>
            </select>
            <input className="input" placeholder="Rounds"
              value={rounds}
              onChange={(e) => setRounds(e.target.value)} />
          </div>
          <textarea className="input" rows={3}
            placeholder="Agents, one per line: Name: Role"
            value={agentsText}
            onChange={(e) => setAgentsText(e.target.value)} />
          <textarea className="input" rows={4}
            placeholder="Prompt for the team"
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)} />
          <button className="btn-primary"
            disabled={readOnly || busy !== "" || !prompt.trim()}
            onClick={() => void act("team", async () => {
              const agents = agentsText.split("\n")
                .map((row) => {
                  const [name, role] = row.split(":");
                  return { name: (name || "").trim(),
                    role: (role || "Assistant").trim(),
                    model: "hub-fast" };
                }).filter((a) => a.name);
              const r = await superAgents.runTeam(
                mode, prompt, agents, parseInt(rounds) || 2);
              setMessages(r.messages);
            }, "Team run finished.")}>Run team</button>
        </div>
      </div>
      <div className="card">
        <h2 className="font-semibold">Transcript</h2>
        {messages.length === 0 && <p className="text-sm opacity-80">
          No run yet.</p>}
        {messages.map((m, i) => (
          <div key={i} className="mt-3 border-t pt-2 text-sm">
            <p><strong>{m.agent}</strong> · {m.role} · {m.kind}</p>
            {m.error
              ? <p className="text-red-500">{m.error}</p>
              : <Markdown text={m.text} />}
          </div>
        ))}
      </div>
    </div>
  );
}
