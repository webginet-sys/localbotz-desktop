import { useCallback, useEffect, useState } from "react";
import { Page, Section } from "./common";
import {
  BROWSER_PERMISSION_CARDS,
  DEFAULT_BROWSER_PERMISSIONS,
  browserAgent,
  domainOf,
  type BrowserDecision,
  type BrowserPermissionKey,
  type BrowserPermissions as BrowserPermissionState,
  type BrowserWebsite,
} from "../../lib/browserAgent";

const DECISION_OPTIONS: { value: BrowserDecision; label: string }[] = [
  { value: "ask", label: "Ask" },
  { value: "allow", label: "Allow" },
  { value: "deny", label: "Deny" },
];

function decisionPill(decision: BrowserDecision): string {
  if (decision === "allow") return "pill";
  if (decision === "deny") return "pill bad";
  return "pill warn";
}

function formatTime(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  });
}

/**
 * Settings > Browser permissions — what the Browser Agent may do
 * without asking. One Ask / Allow / Deny card per kind of action,
 * plus saved choices for single websites. "Ask" is the safe
 * starting point for everything; nothing is allowed silently until
 * the user picks Allow here or on an approval card.
 */
export default function BrowserPermissions({
  readOnly = false,
}: {
  readOnly?: boolean;
}) {
  const [permissions, setPermissions] = useState<BrowserPermissionState>({
    ...DEFAULT_BROWSER_PERMISSIONS,
  });
  const [websites, setWebsites] = useState<BrowserWebsite[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loadError, setLoadError] = useState("");
  const [newDomain, setNewDomain] = useState("");
  const [newDecision, setNewDecision] = useState<BrowserDecision>("ask");

  const load = useCallback(async () => {
    setLoadError("");
    try {
      const [perms, sites] = await Promise.all([
        browserAgent.getPermissions(),
        browserAgent.websites(),
      ]);
      setPermissions(perms);
      setWebsites(sites);
      setLoaded(true);
    } catch (e) {
      setLoadError(
        `Could not load browser permissions: ${(e as Error).message} ` +
          "The choices below are the safe starting point (Ask for everything) " +
          "and may not be what is saved. Check that LocalBotz is fully started, then try again.",
      );
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const changeCard = async (key: BrowserPermissionKey, decision: BrowserDecision) => {
    if (readOnly || busy) return;
    const before = permissions;
    const next = { ...permissions, [key]: decision };
    setPermissions(next);
    setBusy(key);
    setError("");
    setNotice("");
    try {
      setPermissions(await browserAgent.setPermissions(next, { key, decision }));
      const label = BROWSER_PERMISSION_CARDS.find((c) => c.key === key)?.label ?? key;
      setNotice(
        decision === "ask"
          ? `Saved. LocalBotz will ask first: ${label}.`
          : decision === "allow"
            ? `Saved. LocalBotz may do this without asking: ${label}.`
            : `Saved. LocalBotz must not do this: ${label}.`,
      );
    } catch (e) {
      setPermissions(before);
      setError(`Your choice was not saved: ${(e as Error).message} Nothing was changed.`);
    } finally {
      setBusy("");
    }
  };

  const changeWebsite = async (domain: string, decision: BrowserDecision) => {
    if (readOnly || busy) return;
    const before = websites;
    setWebsites((list) =>
      list.map((w) => (w.domain === domain ? { ...w, decision } : w)),
    );
    setBusy(`site-${domain}`);
    setError("");
    setNotice("");
    try {
      await browserAgent.setWebsite(domain, decision);
      setNotice(
        decision === "ask"
          ? `Saved. LocalBotz will ask before using ${domain}.`
          : decision === "allow"
            ? `Saved. LocalBotz may use ${domain} without asking.`
            : `Saved. LocalBotz must not use ${domain}.`,
      );
      setWebsites(await browserAgent.websites());
    } catch (e) {
      setWebsites(before);
      setError(`Your choice was not saved: ${(e as Error).message} Nothing was changed.`);
    } finally {
      setBusy("");
    }
  };

  const addWebsite = async () => {
    if (readOnly || busy) return;
    const domain = domainOf(newDomain.trim()).toLowerCase();
    if (!domain || (!domain.includes(".") && domain !== "localhost")) {
      setError("Type a website address first, like example.com.");
      return;
    }
    setBusy("add-site");
    setError("");
    setNotice("");
    try {
      await browserAgent.setWebsite(domain, newDecision);
      setWebsites(await browserAgent.websites());
      setNewDomain("");
      setNotice(`Saved ${domain}.`);
    } catch (e) {
      setError(`That website was not saved: ${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  };

  const controlsDisabled = readOnly || !loaded;

  return (
    <Page
      title="Browser permissions"
      sub="What the Browser Agent may do without asking you first."
    >
      {readOnly && (
        <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          LocalBotz is read-only right now, so these choices cannot be changed. They
          still apply to any task that is already running.
        </p>
      )}
      {loadError && (
        <div className="rounded-md bg-red-50 px-3 py-2 text-sm text-red-800 dark:bg-red-950 dark:text-red-200">
          {loadError}{" "}
          <button type="button" className="font-semibold underline" onClick={() => void load()}>
            Try again
          </button>
        </div>
      )}
      {error && <p className="text-sm text-red-700 dark:text-red-300">{error}</p>}
      {notice && <p className="text-sm text-teal-700 dark:text-teal-300">{notice}</p>}

      <Section title="What LocalBotz may do">
        <p className="text-sm text-gray-500">
          <strong>Ask</strong> means LocalBotz stops and shows you an approval card
          first. <strong>Allow</strong> means it may go ahead without asking.{" "}
          <strong>Deny</strong> means it must not do it at all. When you are not sure,
          leave it on Ask.
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          {BROWSER_PERMISSION_CARDS.map((card) => (
            <div
              key={card.key}
              className="rounded-xl border border-gray-200 p-4 dark:border-slate-700"
            >
              <div className="flex items-start justify-between gap-3">
                <div className="text-sm font-semibold">
                  <span aria-hidden>{card.icon}</span> {card.label}
                </div>
                <span className={decisionPill(permissions[card.key])}>
                  {DECISION_OPTIONS.find((o) => o.value === permissions[card.key])?.label}
                </span>
              </div>
              <p className="mt-1 text-sm text-gray-500">{card.hint}</p>
              <label className="label mt-3" htmlFor={`browser-perm-${card.key}`}>
                {card.label}
              </label>
              <select
                id={`browser-perm-${card.key}`}
                className="input"
                value={permissions[card.key]}
                disabled={controlsDisabled || busy !== ""}
                onChange={(e) =>
                  void changeCard(card.key, e.target.value as BrowserDecision)
                }
              >
                {DECISION_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                    {o.value === "ask"
                      ? " — ask me first"
                      : o.value === "allow"
                        ? " — go ahead without asking"
                        : " — never do this"}
                  </option>
                ))}
              </select>
              {busy === card.key && (
                <p className="mt-1 text-xs text-gray-500">Saving…</p>
              )}
            </div>
          ))}
        </div>
        <p className="text-xs text-gray-500">
          Saved logins are only filled when “Fill saved credentials” allows it or you
          approve that one step. LocalBotz never shows you a saved password on this page.
        </p>
      </Section>

      <Section title="Websites">
        <p className="text-sm text-gray-500">
          A choice saved for one website wins over the general “Visit websites” card
          for that website. Set a website back to <strong>Ask</strong> to be asked
          every time again.
        </p>
        {websites.length === 0 ? (
          <p className="text-sm text-gray-500">
            No websites saved yet. When you pick “Always allow this website” on an
            approval card, it will appear here. You can also add one below.
          </p>
        ) : (
          <ul className="divide-y divide-gray-100 dark:divide-slate-800">
            {websites.map((site) => (
              <li
                key={site.domain}
                className="flex flex-wrap items-center justify-between gap-3 py-2"
              >
                <div className="min-w-0">
                  <div className="break-all text-sm font-medium">
                    🌐 {site.domain}{" "}
                    <span className={decisionPill(site.decision)}>
                      {DECISION_OPTIONS.find((o) => o.value === site.decision)?.label}
                    </span>
                  </div>
                  {site.lastUsed && (
                    <div className="text-xs text-gray-500">
                      Last used {formatTime(site.lastUsed)}
                    </div>
                  )}
                </div>
                <label className="sr-only" htmlFor={`browser-site-${site.domain}`}>
                  Permission for {site.domain}
                </label>
                <select
                  id={`browser-site-${site.domain}`}
                  className="input !w-auto"
                  value={site.decision}
                  disabled={controlsDisabled || busy !== ""}
                  onChange={(e) =>
                    void changeWebsite(site.domain, e.target.value as BrowserDecision)
                  }
                >
                  {DECISION_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>
                      {o.label}
                    </option>
                  ))}
                </select>
              </li>
            ))}
          </ul>
        )}

        <div className="flex flex-wrap items-end gap-2">
          <div className="min-w-52 flex-1">
            <label className="label" htmlFor="browser-site-new">
              Add a website
            </label>
            <input
              id="browser-site-new"
              className="input"
              value={newDomain}
              onChange={(e) => setNewDomain(e.target.value)}
              placeholder="example.com"
              disabled={controlsDisabled || busy !== ""}
            />
          </div>
          <div>
            <label className="label" htmlFor="browser-site-new-decision">
              Choice
            </label>
            <select
              id="browser-site-new-decision"
              className="input !w-auto"
              value={newDecision}
              disabled={controlsDisabled || busy !== ""}
              onChange={(e) => setNewDecision(e.target.value as BrowserDecision)}
            >
              {DECISION_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            className="btn-primary"
            disabled={controlsDisabled || busy !== "" || !newDomain.trim()}
            onClick={() => void addWebsite()}
          >
            {busy === "add-site" ? "Saving…" : "Add website"}
          </button>
        </div>
      </Section>
    </Page>
  );
}
