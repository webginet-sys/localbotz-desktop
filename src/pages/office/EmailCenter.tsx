import { useCallback, useEffect, useState } from "react";
import {
  office, type EmailDraft, type EmailSettings, type EmailTemplate,
  type InboxMessage,
} from "../../lib/office";
import {
  OfficeHeader, State, Notice, Field, fmtDateTime, errText, downloadText,
} from "./shared";

/** Email centre — drafts, templates, AI drafting help, mail settings
 * and inbox. Passwords are write-only (same pattern as the Video Kit
 * SecretField): typed once, sent to the sidecar, cleared from the
 * form and never displayed back. Webginet Team original. */

type Tab = "drafts" | "templates" | "inbox" | "settings";
const TABS: { id: Tab; label: string }[] = [
  { id: "drafts", label: "Drafts" },
  { id: "templates", label: "Templates" },
  { id: "inbox", label: "Inbox" },
  { id: "settings", label: "Settings" },
];

const EMPTY_DRAFT = { to: "", cc: "", subject: "", body: "", template_id: "" };

export default function EmailCenter({ readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<Tab>("drafts");
  const [drafts, setDrafts] = useState<EmailDraft[]>([]);
  const [templates, setTemplates] = useState<EmailTemplate[]>([]);
  const [settings, setSettings] = useState<EmailSettings | null>(null);
  const [inbox, setInbox] = useState<InboxMessage[]>([]);
  const [inboxError, setInboxError] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");

  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState(EMPTY_DRAFT);
  const [aiPrompt, setAiPrompt] = useState("");
  const [templateEdits, setTemplateEdits] = useState<Record<string, EmailTemplate>>({});
  const [smtpPassword, setSmtpPassword] = useState("");
  const [imapPassword, setImapPassword] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const [d, t, s] = await Promise.all([
        office.listDrafts(),
        office.listTemplates().catch(() => [] as EmailTemplate[]),
        office.emailSettings().catch(() => null),
      ]);
      setDrafts(d); setTemplates(t); setSettings(s);
      setError("");
    } catch (e) {
      setError(errText(e, "Could not load the email centre."));
    } finally { setLoading(false); }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const loadInbox = useCallback(async () => {
    setBusy("inbox"); setInboxError("");
    try {
      setInbox(await office.inbox());
    } catch (e) {
      setInbox([]);
      setInboxError(errText(e, "Could not read the inbox."));
    } finally { setBusy(""); }
  }, []);

  useEffect(() => {
    if (tab === "inbox" && settings && (settings.inbox_configured || settings.imap_host)) {
      void loadInbox();
    }
  }, [tab, settings, loadInbox]);

  async function act(key: string, fn: () => Promise<unknown>, ok: string) {
    setBusy(key); setNotice("");
    try { await fn(); if (ok) setNotice(ok); await refresh(); }
    catch (e) { setNotice(errText(e, "Something went wrong.")); }
    finally { setBusy(""); }
  }

  async function saveDraft() {
    if (!form.subject.trim() && !form.body.trim()) {
      setNotice("Write a subject or a message first."); return;
    }
    await act("save-draft", async () => {
      const body = { ...form, template_id: form.template_id || null };
      if (editingId) await office.updateDraft(editingId, body);
      else await office.createDraft(body);
      setForm(EMPTY_DRAFT); setEditingId(null);
    }, editingId ? "Draft saved." : "Draft created.");
  }

  async function aiHelp() {
    if (!aiPrompt.trim()) {
      setNotice("Tell the agent what the email should say first."); return;
    }
    setBusy("ai"); setNotice("");
    try {
      const r = await office.aiDraft(aiPrompt.trim(), editingId ?? undefined);
      setForm((f) => ({
        ...f,
        subject: r.subject || f.subject,
        body: r.body || f.body,
      }));
      setNotice("AI draft ready below — check it before sending.");
    } catch (e) {
      setNotice(errText(e, "AI drafting failed. Is a model loaded?"));
    } finally { setBusy(""); }
  }

  async function exportEml(d: EmailDraft) {
    setBusy(`eml-${d.id}`); setNotice("");
    try {
      const r = await office.eml(d.id);
      const fallback = [
        `To: ${d.to}`, d.cc ? `Cc: ${d.cc}` : "", `Subject: ${d.subject}`,
        "Content-Type: text/plain; charset=utf-8", "", d.body,
      ].filter(Boolean).join("\r\n");
      downloadText(r.filename || "email.eml", r.eml || fallback, "message/rfc822");
      setNotice("Email file (.eml) downloaded.");
    } catch (e) {
      setNotice(errText(e, "Could not export that email."));
    } finally { setBusy(""); }
  }

  function applyTemplate(t: EmailTemplate) {
    setForm((f) => ({ ...f, subject: t.subject, body: t.body, template_id: t.id }));
    setTab("drafts");
    setNotice(`Template “${t.name}” loaded into the draft form.`);
  }

  async function saveSettings() {
    if (!settings) return;
    setBusy("settings"); setNotice("");
    const body: Record<string, unknown> = {
      smtp_host: settings.smtp_host, smtp_port: settings.smtp_port,
      smtp_user: settings.smtp_user, smtp_from: settings.smtp_from,
      smtp_use_tls: settings.smtp_use_tls,
      imap_host: settings.imap_host, imap_port: settings.imap_port,
      imap_user: settings.imap_user, imap_use_ssl: settings.imap_use_ssl,
    };
    // Write-only: only sent when a new password was typed, then cleared.
    if (smtpPassword) body.smtp_password = smtpPassword;
    if (imapPassword) body.imap_password = imapPassword;
    try {
      await office.saveEmailSettings(body);
      setSmtpPassword(""); setImapPassword("");
      setNotice("Email settings saved. Passwords stay on this PC and are never shown back.");
      await refresh();
    } catch (e) {
      setNotice(errText(e, "Could not save email settings."));
    } finally { setBusy(""); }
  }

  const set = (patch: Partial<EmailSettings>) =>
    setSettings((s) => (s ? { ...s, ...patch } : s));

  return (
    <div className="space-y-4">
      <OfficeHeader
        title="Email Centre"
        sub="Write drafts, use templates, get AI drafting help and send from your own mailbox."
      />
      <Notice text={notice} />

      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Email centre">
        {TABS.map((t) => (
          <button key={t.id} role="tab" aria-selected={tab === t.id}
            className={tab === t.id ? "btn-primary !py-1.5 text-sm" : "btn-ghost !py-1.5 text-sm"}
            onClick={() => setTab(t.id)}>
            {t.label}
          </button>
        ))}
      </div>

      <State loading={loading} error={error} empty={false} emptyText=""
        onRetry={() => void refresh()} />

      {!loading && !error && tab === "drafts" && (
        <div className="grid items-start gap-4 lg:grid-cols-2">
          <section className="card space-y-3">
            <h2 className="section-title">{editingId ? "Edit draft" : "Compose"}</h2>
            <Field label="Start from a template (optional)">
              <select className="input" value={form.template_id} disabled={readOnly}
                onChange={(e) => {
                  const t = templates.find((x) => x.id === e.target.value);
                  if (t) applyTemplate(t);
                  else setForm({ ...form, template_id: "" });
                }}>
                <option value="">No template</option>
                {templates.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </Field>
            <div className="rounded-lg p-3 space-y-2" style={{ background: "var(--accent-soft)" }}>
              <span className="label">AI draft help</span>
              <textarea className="input" rows={2} value={aiPrompt} disabled={readOnly}
                placeholder="e.g. Polite follow-up to a client about our quotation, ask for a meeting this week"
                onChange={(e) => setAiPrompt(e.target.value)} />
              <button className="btn-ghost !py-1.5 text-sm"
                disabled={readOnly || busy === "ai" || !aiPrompt.trim()}
                onClick={() => void aiHelp()}>
                {busy === "ai" ? "Drafting…" : "Draft with AI"}
              </button>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label="To">
                <input className="input" type="email" value={form.to} disabled={readOnly}
                  placeholder="name@company.com"
                  onChange={(e) => setForm({ ...form, to: e.target.value })} />
              </Field>
              <Field label="Cc (optional)">
                <input className="input" value={form.cc} disabled={readOnly}
                  onChange={(e) => setForm({ ...form, cc: e.target.value })} />
              </Field>
            </div>
            <Field label="Subject">
              <input className="input" value={form.subject} disabled={readOnly}
                onChange={(e) => setForm({ ...form, subject: e.target.value })} />
            </Field>
            <Field label="Message">
              <textarea className="input" rows={8} value={form.body} disabled={readOnly}
                onChange={(e) => setForm({ ...form, body: e.target.value })} />
            </Field>
            <div className="flex flex-wrap gap-2">
              <button className="btn-primary" disabled={readOnly || busy === "save-draft"}
                onClick={() => void saveDraft()}>
                {busy === "save-draft" ? "Saving…" : editingId ? "Save draft" : "Save as draft"}
              </button>
              {editingId && (
                <>
                  <button className="btn-ghost" disabled={readOnly || busy === `send-${editingId}`}
                    onClick={() => void act(`send-${editingId}`,
                      () => office.sendDraft(editingId), "Email sent.")}>
                    Send now
                  </button>
                  <button className="btn-ghost" onClick={() => {
                    setEditingId(null); setForm(EMPTY_DRAFT);
                  }}>New draft</button>
                </>
              )}
            </div>
            {settings && !settings.configured && !settings.smtp_host && (
              <p className="text-sm" style={{ color: "var(--muted)" }}>
                Sending needs your mail server details — add them in the Settings tab.
                You can still save drafts and export .eml files.
              </p>
            )}
          </section>

          <section className="space-y-2">
            <h2 className="section-title">Drafts ({drafts.length})</h2>
            {drafts.length === 0 && (
              <p className="card text-sm" style={{ color: "var(--muted)" }}>
                No drafts yet. Compose your first email on the left.
              </p>
            )}
            {drafts.map((d) => (
              <article key={d.id} className="card space-y-1 !py-3">
                <p className="font-semibold">{d.subject || "(no subject)"}</p>
                <p className="text-xs" style={{ color: "var(--muted)" }}>
                  {d.to ? `To ${d.to} · ` : ""}{d.status}
                  {d.updated_at ? ` · ${fmtDateTime(d.updated_at)}` : ""}
                </p>
                {d.body && (
                  <p className="line-clamp-2 text-sm" style={{ color: "var(--muted)" }}>{d.body}</p>
                )}
                <div className="flex flex-wrap gap-1 pt-1">
                  <button className="btn-ghost !py-1 text-xs" disabled={readOnly}
                    onClick={() => {
                      setEditingId(d.id);
                      setForm({
                        to: d.to, cc: d.cc, subject: d.subject, body: d.body,
                        template_id: d.template_id ?? "",
                      });
                    }}>Open</button>
                  <button className="btn-ghost !py-1 text-xs"
                    disabled={readOnly || busy === `send-${d.id}`}
                    onClick={() => void act(`send-${d.id}`, () => office.sendDraft(d.id),
                      "Email sent.")}>
                    {busy === `send-${d.id}` ? "Sending…" : "Send"}
                  </button>
                  <button className="btn-ghost !py-1 text-xs" disabled={busy === `eml-${d.id}`}
                    onClick={() => void exportEml(d)}>
                    Export .eml
                  </button>
                  <button className="btn-ghost !py-1 text-xs hover:text-red-600"
                    disabled={readOnly || busy === d.id}
                    onClick={() => void act(d.id, async () => {
                      await office.deleteDraft(d.id);
                      if (editingId === d.id) { setEditingId(null); setForm(EMPTY_DRAFT); }
                    }, "Draft deleted.")}>
                    Delete
                  </button>
                </div>
              </article>
            ))}
          </section>
        </div>
      )}

      {!loading && !error && tab === "templates" && (
        <section className="space-y-3">
          {templates.length === 0 && (
            <p className="card text-sm" style={{ color: "var(--muted)" }}>
              No templates yet.
            </p>
          )}
          {templates.map((t) => {
            const edit = templateEdits[t.id] ?? t;
            const dirty = JSON.stringify(edit) !== JSON.stringify(t);
            return (
              <article key={t.id} className="card space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="section-title !mb-0 flex-1">{t.name}</h2>
                  {t.category && <span className="pill">{t.category}</span>}
                  <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly}
                    onClick={() => applyTemplate(edit)}>
                    Use template
                  </button>
                </div>
                <Field label="Template name">
                  <input className="input" value={edit.name} disabled={readOnly}
                    onChange={(e) => setTemplateEdits({
                      ...templateEdits, [t.id]: { ...edit, name: e.target.value },
                    })} />
                </Field>
                <Field label="Subject">
                  <input className="input" value={edit.subject} disabled={readOnly}
                    onChange={(e) => setTemplateEdits({
                      ...templateEdits, [t.id]: { ...edit, subject: e.target.value },
                    })} />
                </Field>
                <Field label="Message">
                  <textarea className="input" rows={5} value={edit.body} disabled={readOnly}
                    onChange={(e) => setTemplateEdits({
                      ...templateEdits, [t.id]: { ...edit, body: e.target.value },
                    })} />
                </Field>
                <button className="btn-primary !py-1.5 text-sm"
                  disabled={readOnly || !dirty || busy === `tpl-${t.id}`}
                  onClick={() => void act(`tpl-${t.id}`, async () => {
                    await office.updateTemplate(t.id, {
                      name: edit.name, subject: edit.subject, body: edit.body,
                      category: edit.category,
                    });
                    setTemplateEdits((prev) => {
                      const next = { ...prev }; delete next[t.id]; return next;
                    });
                  }, "Template saved.")}>
                  {busy === `tpl-${t.id}` ? "Saving…" : "Save template"}
                </button>
              </article>
            );
          })}
        </section>
      )}

      {!loading && !error && tab === "inbox" && (
        <section className="space-y-2">
          {settings && !settings.inbox_configured && !settings.imap_host ? (
            <p className="card text-sm" style={{ color: "var(--muted)" }}>
              Inbox is not set up yet. Add your IMAP server details in the Settings
              tab, then come back here to read new mail.
            </p>
          ) : (
            <>
              <button className="btn-ghost !py-1.5 text-sm" disabled={busy === "inbox"}
                onClick={() => void loadInbox()}>
                {busy === "inbox" ? "Checking…" : "Refresh inbox"}
              </button>
              {inboxError && (
                <p className="card text-sm"><span className="pill bad">Inbox</span> {inboxError}</p>
              )}
              {!inboxError && busy !== "inbox" && inbox.length === 0 && (
                <p className="card text-sm" style={{ color: "var(--muted)" }}>
                  No messages to show.
                </p>
              )}
              {inbox.map((m) => (
                <article key={m.id || `${m.from}-${m.subject}`} className="card !py-3">
                  <p className="font-semibold">
                    {m.subject} {m.unread && <span className="pill">new</span>}
                  </p>
                  <p className="text-xs" style={{ color: "var(--muted)" }}>
                    {m.from}{m.date ? ` · ${fmtDateTime(m.date)}` : ""}
                  </p>
                  {m.preview && (
                    <p className="line-clamp-2 text-sm" style={{ color: "var(--muted)" }}>
                      {m.preview}
                    </p>
                  )}
                </article>
              ))}
            </>
          )}
        </section>
      )}

      {!loading && !error && tab === "settings" && (
        settings === null ? (
          <p className="card text-sm" style={{ color: "var(--muted)" }}>
            Email settings could not be loaded. Check the engine is running, then refresh.
          </p>
        ) : (
          <section className="card space-y-4">
            <div>
              <h2 className="section-title">Sending (SMTP)</h2>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="SMTP host">
                  <input className="input" value={settings.smtp_host} disabled={readOnly}
                    placeholder="smtp.yourcompany.com"
                    onChange={(e) => set({ smtp_host: e.target.value })} />
                </Field>
                <Field label="SMTP port">
                  <input className="input" type="number" value={settings.smtp_port ?? ""}
                    disabled={readOnly} placeholder="587"
                    onChange={(e) => set({
                      smtp_port: e.target.value === "" ? null : Number(e.target.value),
                    })} />
                </Field>
                <Field label="SMTP user name">
                  <input className="input" value={settings.smtp_user} disabled={readOnly}
                    autoComplete="username"
                    onChange={(e) => set({ smtp_user: e.target.value })} />
                </Field>
                <Field label="From address">
                  <input className="input" type="email" value={settings.smtp_from}
                    disabled={readOnly} placeholder="you@yourcompany.com"
                    onChange={(e) => set({ smtp_from: e.target.value })} />
                </Field>
                <Field label={`SMTP password ${settings.smtp_password_set ? "(saved — type to replace)" : "(not saved yet)"}`}>
                  <input className="input" type="password" value={smtpPassword}
                    disabled={readOnly} autoComplete="new-password"
                    placeholder="Write-only — never shown back"
                    onChange={(e) => setSmtpPassword(e.target.value)} />
                </Field>
                <label className="flex items-center gap-2 self-end pb-2 text-sm">
                  <input type="checkbox" checked={settings.smtp_use_tls} disabled={readOnly}
                    onChange={(e) => set({ smtp_use_tls: e.target.checked })} />
                  Use TLS (recommended)
                </label>
              </div>
            </div>
            <div>
              <h2 className="section-title">Inbox (IMAP, optional)</h2>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label="IMAP host">
                  <input className="input" value={settings.imap_host} disabled={readOnly}
                    placeholder="imap.yourcompany.com"
                    onChange={(e) => set({ imap_host: e.target.value })} />
                </Field>
                <Field label="IMAP port">
                  <input className="input" type="number" value={settings.imap_port ?? ""}
                    disabled={readOnly} placeholder="993"
                    onChange={(e) => set({
                      imap_port: e.target.value === "" ? null : Number(e.target.value),
                    })} />
                </Field>
                <Field label="IMAP user name">
                  <input className="input" value={settings.imap_user} disabled={readOnly}
                    autoComplete="username"
                    onChange={(e) => set({ imap_user: e.target.value })} />
                </Field>
                <Field label={`IMAP password ${settings.imap_password_set ? "(saved — type to replace)" : "(not saved yet)"}`}>
                  <input className="input" type="password" value={imapPassword}
                    disabled={readOnly} autoComplete="new-password"
                    placeholder="Write-only — never shown back"
                    onChange={(e) => setImapPassword(e.target.value)} />
                </Field>
                <label className="flex items-center gap-2 self-end pb-2 text-sm">
                  <input type="checkbox" checked={settings.imap_use_ssl} disabled={readOnly}
                    onChange={(e) => set({ imap_use_ssl: e.target.checked })} />
                  Use SSL (recommended)
                </label>
              </div>
            </div>
            <p className="text-sm" style={{ color: "var(--muted)" }}>
              Passwords are sent once to the LocalBotz engine on this PC, cleared
              from this form, and never displayed back.
            </p>
            <div className="flex flex-wrap gap-2">
              <button className="btn-primary" disabled={readOnly || busy === "settings"}
                onClick={() => void saveSettings()}>
                {busy === "settings" ? "Saving…" : "Save settings"}
              </button>
              <button className="btn-ghost" disabled={readOnly || busy === "test"}
                onClick={() => void act("test", async () => {
                  const msg = await office.testEmail();
                  setNotice(msg);
                }, "")}>
                {busy === "test" ? "Testing…" : "Test connection"}
              </button>
            </div>
          </section>
        )
      )}
    </div>
  );
}
