import { useCallback, useEffect, useState } from "react";
import { Page, Section, Segmented, Toggle } from "./common";
import {
  DEFAULT_PROTOCOLS,
  PERMISSION_CATEGORIES,
  permissions,
  type PermissionAuditEntry,
  type PermissionCategory,
  type PermissionDecision,
  type PermissionDefault,
  type PermissionItem,
  type PermissionState,
} from "../../lib/permissions";

const DECISION_OPTIONS: { value: PermissionDecision; label: string }[] = [
  { value: "allow", label: "Allow" },
  { value: "ask", label: "Ask" },
  { value: "deny", label: "Deny" },
];

function formatTime(iso: string | null): string {
  if (!iso) return "Never";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

function categoryLabel(id: string): string {
  return PERMISSION_CATEGORIES.find((c) => c.id === id)?.label ?? id;
}

/** Two big radio cards with a check mark on the chosen one. */
function DefaultCards({
  label,
  value,
  options,
  disabled,
  onChange,
}: {
  label: string;
  value: PermissionDefault;
  options: { value: PermissionDefault; title: string; hint: string }[];
  disabled: boolean;
  onChange: (v: PermissionDefault) => void;
}) {
  return (
    <div className="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label={label}>
      {options.map((o) => {
        const selected = value === o.value;
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={selected}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            className={`rounded-xl border p-4 text-left disabled:opacity-50 ${
              selected
                ? "border-teal-600 bg-teal-50 dark:border-teal-400 dark:bg-teal-950"
                : "border-gray-200 bg-white hover:border-gray-300 dark:border-slate-700 dark:bg-slate-900 dark:hover:border-slate-600"
            }`}
          >
            <span className="flex items-center justify-between gap-2">
              <span className="text-sm font-semibold">{o.title}</span>
              <span
                aria-hidden
                className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-xs font-bold ${
                  selected
                    ? "bg-teal-600 text-white dark:bg-teal-400 dark:text-slate-900"
                    : "border border-gray-300 text-transparent dark:border-slate-600"
                }`}
              >
                ✓
              </span>
            </span>
            <span className="mt-1 block text-xs text-gray-500">{o.hint}</span>
          </button>
        );
      })}
    </div>
  );
}

/**
 * Settings > Permissions. Simple rule: LocalBotz asks first, unless
 * you saved an "allow" for that one item. Every saved rule can be
 * changed or taken back (revoked) here, and the audit log shows what
 * was allowed, asked about, or denied.
 */
export default function Permissions({ readOnly = false }: { readOnly?: boolean }) {
  const [state, setState] = useState<PermissionState | null>(null);
  const [audit, setAudit] = useState<PermissionAuditEntry[]>([]);
  const [auditError, setAuditError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [open, setOpen] = useState<PermissionCategory | "">("");

  const refresh = useCallback(async () => {
    const [stateResult, auditResult] = await Promise.allSettled([
      permissions.getState(),
      permissions.getAudit(),
    ]);
    if (stateResult.status === "fulfilled") {
      setState(stateResult.value);
      setError("");
    } else {
      setError((stateResult.reason as Error).message);
    }
    if (auditResult.status === "fulfilled") {
      setAudit(auditResult.value);
      setAuditError("");
    } else {
      setAuditError((auditResult.reason as Error).message);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  /** Run one save, then re-read the truth from the sidecar. */
  const save = async (key: string, run: () => Promise<unknown>, done: string) => {
    if (readOnly) return;
    setBusy(key);
    setNotice("");
    try {
      await run();
      setNotice(done);
      await refresh();
    } catch (e) {
      setNotice(`Not saved: ${(e as Error).message}`);
      await refresh();
    } finally {
      setBusy("");
    }
  };

  const setDefault = (which: "action" | "web", value: PermissionDefault) => {
    if (!state) return;
    const action = which === "action" ? value : state.actionDefault;
    const web = which === "web" ? value : state.webDefault;
    // Show the tap at once; refresh() in save() confirms or undoes it.
    setState({ ...state, actionDefault: action, webDefault: web });
    void save("defaults", () => permissions.setDefaults(action, web), "Default saved.");
  };

  const setItemDecision = (item: PermissionItem, decision: PermissionDecision) =>
    save(
      `${item.category}:${item.item}`,
      () => permissions.setItem(item.category, item.item, decision),
      `${item.label}: now set to “${decision}”.`,
    );

  const revoke = (item: PermissionItem) => {
    if (
      !window.confirm(
        `Take back the saved rule for “${item.label}”? LocalBotz will ask you again next time.`,
      )
    ) {
      return;
    }
    void save(
      `${item.category}:${item.item}`,
      () => permissions.revoke(item.category, item.item),
      `Saved rule for ${item.label} removed.`,
    );
  };

  const itemsFor = (category: PermissionCategory): PermissionItem[] => {
    const saved = state?.items[category] ?? [];
    if (category !== "direct_network_protocols" || saved.length > 0) return saved;
    // Nothing seeded yet: show the usual protocols, all off.
    return DEFAULT_PROTOCOLS.map((p) => ({
      category,
      item: p.item,
      label: p.label,
      detail: p.detail,
      decision: null,
      lastUsed: null,
    }));
  };

  const itemRow = (item: PermissionItem) => {
    const key = `${item.category}:${item.item}`;
    const itemBusy = busy === key;
    return (
      <div
        key={key}
        className="flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 py-3 first:border-t-0 dark:border-slate-800"
      >
        <div className="min-w-52">
          <div className="text-sm font-medium">{item.label}</div>
          {item.detail && <div className="text-xs text-gray-500">{item.detail}</div>}
          <div className="text-xs text-gray-500">
            Last used: {formatTime(item.lastUsed)}
            {item.decision === null && " · No rule saved yet"}
          </div>
        </div>
        <div className="flex items-center gap-2">
          {item.category === "direct_network_protocols" ? (
            <>
              <span className="text-xs text-gray-500">
                {item.decision === "allow" ? "On" : "Off"}
              </span>
              <Toggle
                checked={item.decision === "allow"}
                disabled={readOnly || itemBusy}
                label={`Allow ${item.label}`}
                onChange={(on) => void setItemDecision(item, on ? "allow" : "deny")}
              />
            </>
          ) : (
            <Segmented<PermissionDecision>
              label={`Permission for ${item.label}`}
              value={item.decision ?? "ask"}
              options={DECISION_OPTIONS}
              disabled={readOnly || itemBusy}
              onChange={(d) => void setItemDecision(item, d)}
            />
          )}
          {item.decision !== null && (
            <button
              type="button"
              className="btn-ghost !py-1 text-sm hover:text-red-600"
              disabled={readOnly || itemBusy}
              onClick={() => revoke(item)}
            >
              {itemBusy ? "Working…" : "Revoke"}
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <Page
      title="Permissions"
      sub="Choose what LocalBotz can do without asking you first. When you are not sure, keep “Always ask”."
    >
      {readOnly && (
        <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          LocalBotz is read-only right now. You can look at these settings, but
          you cannot change them.
        </p>
      )}
      {error && (
        <p className="text-sm text-red-700 dark:text-red-300">
          Permissions could not be read: {error}{" "}
          <button type="button" className="underline" onClick={() => void refresh()}>
            Try again
          </button>
        </p>
      )}
      {!state && !error && <p className="text-sm text-gray-500">Reading permissions…</p>}
      {notice && <p className="text-sm text-teal-700 dark:text-teal-300">{notice}</p>}

      {state && (
        <>
          <Section title="Action defaults">
            <p className="text-xs text-gray-500">
              This is the rule for actions like sending a message, changing a
              file, or using a connected app.
            </p>
            <DefaultCards
              label="Action defaults"
              value={state.actionDefault}
              disabled={readOnly || busy === "defaults"}
              onChange={(v) => setDefault("action", v)}
              options={[
                {
                  value: "ask_some",
                  title: "Ask for some actions",
                  hint: "Safe actions can run. LocalBotz asks before risky ones, like sending, deleting, or paying.",
                },
                {
                  value: "always_ask",
                  title: "Always ask",
                  hint: "LocalBotz asks before every action. This is slower, but you stay in control.",
                },
              ]}
            />
          </Section>

          <Section title="Web access defaults">
            <p className="text-xs text-gray-500">
              This is the rule for opening websites.
            </p>
            <DefaultCards
              label="Web access defaults"
              value={state.webDefault}
              disabled={readOnly || busy === "defaults"}
              onChange={(v) => setDefault("web", v)}
              options={[
                {
                  value: "ask_some",
                  title: "Ask for some websites",
                  hint: "Websites you allowed can open. LocalBotz asks before a new or risky website.",
                },
                {
                  value: "always_ask",
                  title: "Always ask",
                  hint: "LocalBotz asks before it opens any website.",
                },
              ]}
            />
          </Section>

          <Section title="Manage permissions">
            <p className="text-xs text-gray-500">
              Rules you saved for single items. A saved rule wins over the
              defaults above. “Revoke” takes a rule back, so LocalBotz asks
              again next time.
            </p>
            <div>
              {PERMISSION_CATEGORIES.map((meta) => {
                const items = itemsFor(meta.id);
                const count = state.counts[meta.id];
                const isOpen = open === meta.id;
                return (
                  <div
                    key={meta.id}
                    className="border-t border-gray-100 first:border-t-0 dark:border-slate-800"
                  >
                    <button
                      type="button"
                      className="flex w-full items-center gap-3 py-3 text-left"
                      aria-expanded={isOpen}
                      onClick={() => setOpen(isOpen ? "" : meta.id)}
                    >
                      <span aria-hidden className="text-lg">
                        {meta.icon}
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-sm font-medium">{meta.label}</span>
                        <span className="block text-xs text-gray-500">{meta.hint}</span>
                      </span>
                      <span className="rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-600 dark:bg-slate-800 dark:text-gray-300">
                        {count === 0 ? "None set" : `${count} set`}
                      </span>
                      <span
                        aria-hidden
                        className={`text-gray-400 transition-transform ${isOpen ? "rotate-90" : ""}`}
                      >
                        ›
                      </span>
                    </button>
                    {isOpen && (
                      <div className="pb-3 pl-9">
                        {meta.id === "direct_network_protocols" && (
                          <p className="pb-1 text-xs text-gray-500">
                            Turn on only the ones you need. These connections
                            can skip the normal web checks, so keep them off
                            unless a tool you trust asks for one.
                          </p>
                        )}
                        {items.length === 0 ? (
                          <p className="py-2 text-sm text-gray-500">
                            Nothing here yet. When LocalBotz asks you about
                            one and you save a rule, it will show here.
                          </p>
                        ) : (
                          items.map(itemRow)
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </Section>

          <Section title="Audit log">
            <div className="flex items-center justify-between gap-3">
              <p className="text-xs text-gray-500">
                What was allowed, denied, or taken back, newest first.
              </p>
              <button
                type="button"
                className="btn-ghost !py-1 shrink-0 text-sm"
                onClick={() => void refresh()}
              >
                Refresh
              </button>
            </div>
            {auditError ? (
              <p className="text-sm text-red-700 dark:text-red-300">
                Audit log could not be read: {auditError}
              </p>
            ) : audit.length === 0 ? (
              <p className="text-sm text-gray-500">
                Nothing yet. Decisions you make will show here.
              </p>
            ) : (
              <div>
                {audit.slice(0, 50).map((entry) => (
                  <div
                    key={entry.id}
                    className="flex flex-wrap items-baseline justify-between gap-2 border-t border-gray-100 py-2 first:border-t-0 dark:border-slate-800"
                  >
                    <div className="min-w-52">
                      <span className="text-sm font-medium">
                        {entry.item || "Permission"}
                      </span>{" "}
                      <span className="text-xs text-gray-500">
                        {entry.category ? categoryLabel(entry.category) : ""}
                        {entry.risk ? ` · ${entry.risk} risk` : ""}
                      </span>
                      {entry.detail && (
                        <div className="text-xs text-gray-500">{entry.detail}</div>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      {entry.decision && (
                        <span
                          className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                            entry.decision.toLowerCase().includes("deny") ||
                            entry.decision.toLowerCase().includes("revoke")
                              ? "bg-red-50 text-red-800 dark:bg-red-950 dark:text-red-200"
                              : "bg-teal-50 text-teal-800 dark:bg-teal-950 dark:text-teal-200"
                          }`}
                        >
                          {entry.decision.replace(/_/g, " ")}
                        </span>
                      )}
                      <span className="text-xs text-gray-500">
                        {formatTime(entry.time)}
                      </span>
                    </div>
                  </div>
                ))}
                {audit.length > 50 && (
                  <p className="pt-2 text-xs text-gray-500">
                    Showing the newest 50 of {audit.length}.
                  </p>
                )}
              </div>
            )}
          </Section>
        </>
      )}
    </Page>
  );
}
