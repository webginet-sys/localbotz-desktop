import { useCallback, useEffect, useState } from "react";
import type { LicenseState } from "../../lib/types";
import { library, type MessagingService, type MessagingState } from "../../lib/libraryConnectors";
import { sidecar } from "../../lib/sidecar";

const SERVICE_ORDER = ["telegram", "discord", "whatsapp"] as const;

function stateClass(state: MessagingService["state"]): string {
  if (state === "connected") return "pill";
  if (state === "saved") return "pill warn";
  if (state === "pending_restart") return "pill bad";
  return "pill bad";
}

export default function MessagingTab({
  license,
  readOnly,
}: {
  license: LicenseState;
  readOnly: boolean;
}) {
  const [plan, setPlan] = useState<string>(license.claims?.plan ?? "free");
  const [planChecked, setPlanChecked] = useState(false);
  const [state, setState] = useState<MessagingState | null>(null);
  const [bots, setBots] = useState<{ id: string; name: string }[]>([]);
  const [folders, setFolders] = useState<string[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [newChat, setNewChat] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const messagingAllowed = plan === "pro" || plan === "team";

  const refresh = useCallback(async () => {
    try {
      const [p, m] = await Promise.all([library.plan(), library.getMessaging()]);
      setPlan(p.plan);
      setState(m);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load messaging.");
    } finally {
      setPlanChecked(true);
    }
  }, []);

  const refreshPickers = useCallback(async () => {
    try {
      const [b, s] = await Promise.all([sidecar.listBots(), sidecar.listSessions()]);
      setBots(b.bots.map((bot) => ({ id: bot.id, name: bot.name })));
      const seen = new Set<string>();
      for (const sess of s.sessions) {
        if (sess.folder) seen.add(sess.folder);
      }
      setFolders([...seen].sort());
    } catch {
      /* pickers stay empty — the rest of the page still works */
    }
  }, []);

  useEffect(() => {
    void refresh();
    void refreshPickers();
  }, [refresh, refreshPickers]);

  const update = async (patch: Parameters<typeof library.updateMessaging>[0]) => {
    setBusy(true);
    setError("");
    try {
      const out = await library.updateMessaging(patch);
      setState(out);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save.");
    } finally {
      setBusy(false);
    }
  };

  const connect = async (svc: MessagingService) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const out = await library.connectService(svc.name, values);
      setState((prev) =>
        prev ? { ...prev, services: { ...prev.services, [svc.name]: out } } : prev,
      );
      if (out.error) setError(out.error);
      else setNotice(`${svc.label}: ${out.status}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not connect.");
    } finally {
      setBusy(false);
    }
  };

  const disconnect = async (svc: MessagingService) => {
    setBusy(true);
    setError("");
    try {
      const out = await library.disconnectService(svc.name);
      setState((prev) =>
        prev ? { ...prev, services: { ...prev.services, [svc.name]: out } } : prev,
      );
      setOpen(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not disconnect.");
    } finally {
      setBusy(false);
    }
  };

  const test = async (svc: MessagingService) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const out = await library.testService(svc.name);
      setState((prev) =>
        prev ? { ...prev, services: { ...prev.services, [svc.name]: out } } : prev,
      );
      if (out.error) setError(out.error);
      else if (out.note) setNotice(out.note);
      else setNotice(`${svc.label}: ${out.status}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not test.");
    } finally {
      setBusy(false);
    }
  };

  if (!planChecked || !state) {
    return <p className="page-sub">Loading messaging…</p>;
  }

  // Plan gate: messaging is a Pro/Team feature (doc §9).
  if (!messagingAllowed) {
    return (
      <div>
        <div className="card border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950">
          <h3 className="font-semibold">Messaging is a Pro/Team feature</h3>
          <p className="mt-1 text-sm text-gray-600 dark:text-gray-300">
            Telegram, Discord and WhatsApp are not included on the Free plan.
            Upgrade to connect messaging and talk to LocalBotz from your phone
            while this PC is on.
          </p>
          <p className="mt-2 text-sm font-medium text-teal-700 dark:text-teal-300">
            Upgrade to Pro or Team to unlock messaging.
          </p>
        </div>
        <div className="mt-4 grid gap-3 md:grid-cols-3">
          {SERVICE_ORDER.map((name) => {
            const svc = state.services[name];
            if (!svc) return null;
            return (
              <div key={name} className="card opacity-60">
                <h3 className="font-semibold">{svc.label}</h3>
                <p className="text-sm text-gray-500">{svc.needs}</p>
                <span className="pill bad mt-2 inline-block">Disabled</span>
              </div>
            );
          })}
        </div>
      </div>
    );
  }

  const services = SERVICE_ORDER.map((n) => state.services[n]).filter(Boolean);

  return (
    <div>
      <p className="page-sub">
        Talk to LocalBotz from your phone while this PC is on. Remote messages
        go to the folder and bot below.
      </p>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
          {error}
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-3 py-2 text-sm text-teal-800">
          {notice}
        </p>
      )}

      <div className="card mt-4 space-y-4">
        <label className="flex items-center justify-between gap-4">
          <span>
            <span className="block font-medium">Messaging enabled</span>
            <span className="text-sm text-gray-500">
              Master switch for all connected services.
            </span>
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={state.enabled}
            className="toggle"
            disabled={readOnly || busy}
            onClick={() => void update({ enabled: !state.enabled })}
          />
        </label>

        <label className="flex items-center justify-between gap-4">
          <span>
            <span className="block font-medium">Allow unattended remote tasks</span>
            <span className="text-sm text-gray-500">
              Off by default. Remote requests can run commands and change files
              without asking — LocalBotz still asks first for risky tools, even
              for remote requests.
            </span>
          </span>
          <button
            type="button"
            role="switch"
            aria-checked={state.allow_unattended}
            className="toggle"
            disabled={readOnly || busy}
            onClick={() => void update({ allow_unattended: !state.allow_unattended })}
          />
        </label>

        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <label className="label" htmlFor="msg-folder">Folder</label>
            <select
              id="msg-folder"
              className="input"
              value={state.folder}
              disabled={readOnly || busy}
              onChange={(e) => void update({ folder: e.target.value })}
            >
              <option value="">No folder (sessions root)</option>
              {folders.map((f) => (
                <option key={f} value={f}>{f}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="msg-bot">Deliver to bot</label>
            <select
              id="msg-bot"
              className="input"
              value={state.deliver_to_bot}
              disabled={readOnly || busy}
              onChange={(e) => void update({ deliver_to_bot: e.target.value })}
            >
              <option value="">No bot (plain session)</option>
              {bots.map((b) => (
                <option key={b.id} value={b.id}>{b.name}</option>
              ))}
            </select>
          </div>
        </div>
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-3">
        {services.map((svc) => (
          <div key={svc.name} className="card">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h3 className="font-semibold">{svc.label}</h3>
                <p className="text-sm text-gray-500">{svc.needs}</p>
              </div>
              <span className={stateClass(svc.state)}>{svc.status}</span>
            </div>
            {svc.state === "pending_restart" && (
              <p className="mt-2 text-xs text-red-700">
                Paused after a failed sign-in — reconnect to resume.
              </p>
            )}
            {svc.detail && svc.state !== "pending_restart" && (
              <p className="mt-2 text-xs text-gray-500">{svc.detail}</p>
            )}
            {svc.config.bot_username && (
              <p className="mt-2 text-xs text-gray-500">@{svc.config.bot_username}</p>
            )}
            {open === svc.name ? (
              <div className="mt-3 space-y-3">
                {svc.fields.map((f) => (
                  <div key={f.key}>
                    <label className="label" htmlFor={`msg-${svc.name}-${f.key}`}>
                      {f.label}
                    </label>
                    <input
                      id={`msg-${svc.name}-${f.key}`}
                      className="input"
                      type={f.secret ? "password" : "text"}
                      autoComplete="off"
                      value={values[f.key] ?? svc.config[f.key] ?? ""}
                      placeholder={f.secret ? "Saved — enter a new value to replace it" : ""}
                      disabled={readOnly || busy}
                      onChange={(e) =>
                        setValues((v) => ({ ...v, [f.key]: e.target.value }))
                      }
                    />
                  </div>
                ))}
                <div className="flex flex-wrap gap-2">
                  <button className="btn-primary" disabled={readOnly || busy} onClick={() => void connect(svc)}>
                    {busy ? "Connecting…" : "Connect"}
                  </button>
                  <button className="btn-ghost" onClick={() => setOpen(null)} disabled={busy}>
                    Cancel
                  </button>
                </div>
              </div>
            ) : (
              <div className="mt-3 flex flex-wrap gap-2">
                <button
                  className="btn-ghost !py-1.5 text-sm"
                  disabled={readOnly || busy}
                  onClick={() => {
                    setOpen(svc.name);
                    setValues({ ...svc.config });
                    setError("");
                    setNotice("");
                  }}
                >
                  {svc.has_config ? "Reconnect" : "Connect"}
                </button>
                {svc.has_config && (
                  <>
                    <button className="btn-ghost !py-1.5 text-sm" disabled={readOnly || busy} onClick={() => void test(svc)}>
                      Test
                    </button>
                    <button
                      className="btn-ghost !py-1.5 text-sm hover:text-red-600"
                      disabled={readOnly || busy}
                      onClick={() => void disconnect(svc)}
                    >
                      Disconnect
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        ))}
      </div>

      <div className="card mt-4">
        <h3 className="section-title">Auto-reply</h3>
        <p className="text-sm text-gray-500">
          Auto-reply answers only your own chat and the one-to-one chats you
          approve below — never groups. Nobody is added automatically; add each
          chat by its chat id.
        </p>
        <div className="mt-3 flex gap-2">
          <input
            className="input"
            value={newChat}
            placeholder="Chat id, e.g. 123456789"
            disabled={readOnly || busy}
            onChange={(e) => setNewChat(e.target.value)}
          />
          <button
            className="btn-primary shrink-0"
            disabled={readOnly || busy || !newChat.trim()}
            onClick={() => {
              void update({ approved_add: newChat.trim() });
              setNewChat("");
            }}
          >
            Add chat
          </button>
        </div>
        {state.approved_chats.length > 0 ? (
          <ul className="mt-3 space-y-1">
            {state.approved_chats.map((chat) => (
              <li key={chat} className="flex items-center justify-between gap-2 text-sm">
                <span className="font-mono">{chat}</span>
                <button
                  className="btn-ghost !py-1 text-xs hover:text-red-600"
                  disabled={readOnly || busy}
                  onClick={() => void update({ approved_remove: chat })}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
        ) : (
          <p className="mt-3 text-sm text-gray-500">No approved chats yet.</p>
        )}
      </div>
    </div>
  );
}
