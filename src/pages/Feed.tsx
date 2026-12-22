import { useCallback, useEffect, useMemo, useState } from "react";
import {
  DEFAULT_FEED_PREFERENCES,
  feedApi,
  formatWhen,
  originLabel,
  type FeedItem,
  type FeedPreferences,
  type RssFeed,
} from "../lib/feedIdeas";

/** Feed — a short daily brief made for you. Read the cards, then save
 * one to your Notebook, turn it into a task or a goal, or dismiss it.
 * Preferences (topics, quiet hours, schedule) and RSS sources live on
 * the right. Cards say honestly whether AI made them or they are
 * basic picks made without AI. */

type SaveKind = "notebook" | "task" | "goal";

const SAVE_ACTIONS: { kind: SaveKind; label: string; doneLabel: string }[] = [
  { kind: "notebook", label: "Save to Notebook", doneLabel: "✓ Saved to Notebook" },
  { kind: "task", label: "Create task", doneLabel: "✓ Task created" },
  { kind: "goal", label: "Create goal", doneLabel: "✓ Goal created" },
];

function OriginPill({ origin }: { origin: string }) {
  const label = originLabel(origin);
  if (!label) return null;
  const basic = label.startsWith("Basic");
  return <span className={`pill${basic ? " warn" : ""}`}>{label}</span>;
}

function FeedCard({
  item,
  readOnly,
  busy,
  done,
  onSave,
  onDismiss,
}: {
  item: FeedItem;
  readOnly: boolean;
  busy: string;
  done: Partial<Record<SaveKind, boolean>>;
  onSave: (item: FeedItem, kind: SaveKind) => void;
  onDismiss: (item: FeedItem) => void;
}) {
  const when = formatWhen(item.published_at);
  const meta = [item.source, when].filter(Boolean).join(" · ");
  return (
    <article className="card">
      <div className="flex flex-wrap items-center gap-2">
        {item.category && <span className="pill">{item.category}</span>}
        <OriginPill origin={item.origin} />
        {meta && <span className="text-xs text-gray-500">{meta}</span>}
      </div>
      <h3 className="mt-2 text-base font-semibold leading-snug">
        {item.url ? (
          <a
            className="hover:underline"
            href={item.url}
            target="_blank"
            rel="noreferrer">
            {item.headline}
          </a>
        ) : (
          item.headline
        )}
      </h3>
      {item.summary && (
        <p className="mt-1 text-sm leading-relaxed text-gray-600 dark:text-slate-300">
          {item.summary}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {SAVE_ACTIONS.map(({ kind, label, doneLabel }) => (
          <button
            key={kind}
            className="btn-ghost !px-3 !py-1.5 text-sm"
            disabled={readOnly || busy !== "" || done[kind]}
            onClick={() => onSave(item, kind)}>
            {busy === `${item.id}:${kind}`
              ? "Working…"
              : done[kind]
                ? doneLabel
                : label}
          </button>
        ))}
        <button
          className="btn-ghost !px-3 !py-1.5 text-sm hover:text-red-600"
          disabled={readOnly || busy !== ""}
          onClick={() => onDismiss(item)}>
          {busy === `${item.id}:dismiss` ? "Removing…" : "Dismiss"}
        </button>
      </div>
    </article>
  );
}

function Toggle({
  label,
  hint,
  checked,
  disabled,
  onChange,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  disabled: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="flex items-start gap-2 text-sm">
      <input
        type="checkbox"
        className="mt-0.5"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>
        {label}
        {hint && <span className="block text-xs text-gray-500">{hint}</span>}
      </span>
    </label>
  );
}

export default function Feed({ readOnly }: { readOnly: boolean }) {
  const [items, setItems] = useState<FeedItem[]>([]);
  const [generatedBy, setGeneratedBy] = useState("");
  const [generatedAt, setGeneratedAt] = useState<string | number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [category, setCategory] = useState("All");
  const [done, setDone] = useState<Record<string, Partial<Record<SaveKind, boolean>>>>({});

  const [prefs, setPrefs] = useState<FeedPreferences>(DEFAULT_FEED_PREFERENCES);
  const [includeText, setIncludeText] = useState("");
  const [avoidText, setAvoidText] = useState("");
  const [prefsError, setPrefsError] = useState("");
  const [prefsDirty, setPrefsDirty] = useState(false);

  const [rss, setRss] = useState<RssFeed[]>([]);
  const [rssError, setRssError] = useState("");
  const [rssUrl, setRssUrl] = useState("");
  const [rssName, setRssName] = useState("");
  const [rssCategory, setRssCategory] = useState("");

  const applyPrefs = useCallback((p: FeedPreferences) => {
    setPrefs(p);
    setIncludeText(p.include_topics.join(", "));
    setAvoidText(p.avoid_topics.join(", "));
    setPrefsDirty(false);
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    const [feedRes, prefsRes, rssRes] = await Promise.allSettled([
      feedApi.list(),
      feedApi.preferences(),
      feedApi.rssList(),
    ]);
    if (feedRes.status === "fulfilled") {
      setItems(feedRes.value.items);
      setGeneratedBy(feedRes.value.generatedBy);
      setGeneratedAt(feedRes.value.generatedAt);
      setError("");
    } else {
      setError((feedRes.reason as Error).message);
    }
    if (prefsRes.status === "fulfilled") {
      applyPrefs(prefsRes.value);
      setPrefsError("");
    } else {
      setPrefsError((prefsRes.reason as Error).message);
    }
    if (rssRes.status === "fulfilled") {
      setRss(rssRes.value);
      setRssError("");
    } else {
      setRssError((rssRes.reason as Error).message);
    }
    setLoading(false);
  }, [applyPrefs]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const categories = useMemo(
    () => ["All", ...new Set(items.map((i) => i.category).filter(Boolean))],
    [items],
  );
  const visible =
    category === "All" ? items : items.filter((i) => i.category === category);

  const regenerate = async () => {
    setBusy("generate");
    setError("");
    setNotice("");
    try {
      const r = await feedApi.generate();
      if (r.items.length > 0) {
        setItems(r.items);
        setGeneratedBy(r.generatedBy);
        setGeneratedAt(r.generatedAt);
        setDone({});
        setCategory("All");
        setNotice(r.message || "Your feed is fresh and ready.");
      } else {
        await refresh();
        setNotice(r.message || "Your feed is fresh and ready.");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const save = async (item: FeedItem, kind: SaveKind) => {
    setBusy(`${item.id}:${kind}`);
    setError("");
    try {
      const r =
        kind === "notebook"
          ? await feedApi.saveNotebook(item.id)
          : kind === "task"
            ? await feedApi.saveTask(item.id)
            : await feedApi.saveGoal(item.id);
      setDone((d) => ({ ...d, [item.id]: { ...d[item.id], [kind]: true } }));
      setNotice(r.message);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const dismiss = async (item: FeedItem) => {
    setBusy(`${item.id}:dismiss`);
    setError("");
    try {
      await feedApi.dismiss(item.id);
      setItems((list) => list.filter((i) => i.id !== item.id));
      setNotice("Removed. We will show less like that.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const patchPrefs = (patch: Partial<FeedPreferences>) => {
    setPrefs((p) => ({ ...p, ...patch }));
    setPrefsDirty(true);
  };

  const splitTopics = (s: string) =>
    s.split(/[,\n]/).map((x) => x.trim()).filter(Boolean);

  const savePrefs = async () => {
    setBusy("prefs");
    setPrefsError("");
    try {
      const saved = await feedApi.savePreferences({
        ...prefs,
        include_topics: splitTopics(includeText),
        avoid_topics: splitTopics(avoidText),
      });
      applyPrefs(saved);
      setNotice("Feed preferences saved.");
    } catch (e) {
      setPrefsError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const addRss = async () => {
    if (!rssUrl.trim()) {
      setRssError("Paste an RSS link first.");
      return;
    }
    setBusy("rss-add");
    setRssError("");
    try {
      const added = await feedApi.rssAdd({
        url: rssUrl,
        name: rssName,
        category: rssCategory,
      });
      setRss((list) =>
        added.url || added.id
          ? [...list.filter((f) => f.id !== added.id), added]
          : list,
      );
      setRssUrl("");
      setRssName("");
      setRssCategory("");
      setNotice("RSS source added. Refresh to pull its latest stories.");
      if (!added.url && !added.id) setRss(await feedApi.rssList());
    } catch (e) {
      setRssError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const refreshRss = async (feed?: RssFeed) => {
    setBusy(feed ? `rss-refresh:${feed.id}` : "rss-refresh-all");
    setRssError("");
    try {
      const r = await feedApi.rssRefresh(feed?.id);
      setNotice(r.message);
      const [list, fresh] = await Promise.allSettled([
        feedApi.rssList(),
        feedApi.list(),
      ]);
      if (list.status === "fulfilled") setRss(list.value);
      if (fresh.status === "fulfilled") {
        setItems(fresh.value.items);
        setGeneratedBy(fresh.value.generatedBy);
        setGeneratedAt(fresh.value.generatedAt);
      }
    } catch (e) {
      setRssError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const deleteRss = async (feed: RssFeed) => {
    setBusy(`rss-delete:${feed.id}`);
    setRssError("");
    try {
      await feedApi.rssDelete(feed);
      setRss((list) => list.filter((f) => f.id !== feed.id));
      setNotice("RSS source removed.");
    } catch (e) {
      setRssError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const listLabel = originLabel(generatedBy);
  const madeWhen = formatWhen(generatedAt);

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="page-title">📰 Feed</h1>
          <p className="page-sub">
            A short brief made for you. Save what matters, dismiss the rest.
            {(listLabel || madeWhen) && (
              <>
                {" "}
                {listLabel && <span className="pill">{listLabel}</span>}{" "}
                {madeWhen && <span>Made {madeWhen}.</span>}
              </>
            )}
          </p>
        </div>
        <button
          className="btn-primary"
          disabled={readOnly || busy !== ""}
          onClick={() => void regenerate()}>
          {busy === "generate" ? "Making your feed…" : "↻ Regenerate feed"}
        </button>
      </div>

      {readOnly && (
        <p className="mt-4 rounded-md bg-amber-50 px-4 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Read-only mode — you can read your feed, but changes need an active
          licence.
        </p>
      )}
      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          Could not load your feed: {error}{" "}
          <button className="underline" onClick={() => void refresh()}>
            Try again
          </button>
        </p>
      )}
      {notice && (
        <p className="mt-4 rounded-md bg-teal-50 px-4 py-2 text-sm text-teal-900 dark:bg-teal-950 dark:text-teal-100">
          {notice}
        </p>
      )}

      <div className="mt-4 grid items-start gap-4 lg:grid-cols-[1fr_340px]">
        <div>
          {categories.length > 2 && (
            <div className="mb-3 flex flex-wrap gap-2" role="group" aria-label="Filter by category">
              {categories.map((c) => (
                <button
                  key={c}
                  className={c === category ? "btn-primary !px-3 !py-1.5 text-sm" : "btn-ghost !px-3 !py-1.5 text-sm"}
                  aria-pressed={c === category}
                  onClick={() => setCategory(c)}>
                  {c}
                </button>
              ))}
            </div>
          )}

          {loading && items.length === 0 ? (
            <p className="card text-sm text-gray-500">Loading your feed…</p>
          ) : visible.length === 0 ? (
            <div className="card text-sm text-gray-500">
              <p className="font-medium text-gray-700 dark:text-slate-200">
                {items.length === 0
                  ? "Nothing in your feed yet."
                  : `Nothing under “${category}” right now.`}
              </p>
              <p className="mt-1">
                {items.length === 0
                  ? "Press “Regenerate feed”, add topics you care about, or add an RSS source — then your brief will appear here."
                  : "Pick another category, or regenerate your feed."}
              </p>
            </div>
          ) : (
            <div className="grid gap-4 xl:grid-cols-2">
              {visible.map((item) => (
                <FeedCard
                  key={item.id || item.headline}
                  item={item}
                  readOnly={readOnly}
                  busy={busy}
                  done={done[item.id] ?? {}}
                  onSave={(i, k) => void save(i, k)}
                  onDismiss={(i) => void dismiss(i)}
                />
              ))}
            </div>
          )}
        </div>

        <div className="grid gap-4">
          <section className="card" aria-label="Feed preferences">
            <h2 className="section-title">Your preferences</h2>
            {prefsError && (
              <p className="mb-2 text-sm text-red-700 dark:text-red-300">
                {prefsError}
              </p>
            )}
            <label className="label" htmlFor="feed-include">
              Topics to include
            </label>
            <textarea
              id="feed-include"
              className="input"
              rows={2}
              value={includeText}
              disabled={readOnly}
              placeholder="e.g. local business, AI tools, cricket"
              onChange={(e) => {
                setIncludeText(e.target.value);
                setPrefsDirty(true);
              }}
            />
            <p className="mt-1 text-xs text-gray-500">Separate topics with commas.</p>

            <label className="label mt-3" htmlFor="feed-avoid">
              Topics to avoid
            </label>
            <textarea
              id="feed-avoid"
              className="input"
              rows={2}
              value={avoidText}
              disabled={readOnly}
              placeholder="e.g. celebrity gossip, crypto prices"
              onChange={(e) => {
                setAvoidText(e.target.value);
                setPrefsDirty(true);
              }}
            />

            <div className="mt-4 grid gap-3">
              <Toggle
                label="Quiet hours"
                hint="Do not make or announce a new feed during these hours."
                checked={prefs.quiet_hours_enabled}
                disabled={readOnly}
                onChange={(v) => patchPrefs({ quiet_hours_enabled: v })}
              />
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="label" htmlFor="feed-quiet-start">From</label>
                  <input
                    id="feed-quiet-start"
                    type="time"
                    className="input"
                    value={prefs.quiet_hours_start}
                    disabled={readOnly || !prefs.quiet_hours_enabled}
                    onChange={(e) => patchPrefs({ quiet_hours_start: e.target.value })}
                  />
                </div>
                <div>
                  <label className="label" htmlFor="feed-quiet-end">Until</label>
                  <input
                    id="feed-quiet-end"
                    type="time"
                    className="input"
                    value={prefs.quiet_hours_end}
                    disabled={readOnly || !prefs.quiet_hours_enabled}
                    onChange={(e) => patchPrefs({ quiet_hours_end: e.target.value })}
                  />
                </div>
              </div>

              <Toggle
                label="Make my feed automatically"
                hint="LocalBotz prepares a fresh feed on this schedule."
                checked={prefs.schedule_enabled}
                disabled={readOnly}
                onChange={(v) => patchPrefs({ schedule_enabled: v })}
              />
              <Toggle
                label="Morning feed"
                checked={prefs.schedule_morning}
                disabled={readOnly || !prefs.schedule_enabled}
                onChange={(v) => patchPrefs({ schedule_morning: v })}
              />
              <Toggle
                label="Evening feed"
                checked={prefs.schedule_evening}
                disabled={readOnly || !prefs.schedule_enabled}
                onChange={(v) => patchPrefs({ schedule_evening: v })}
              />
              <div>
                <label className="label" htmlFor="feed-schedule-time">
                  Schedule time
                </label>
                <input
                  id="feed-schedule-time"
                  type="time"
                  className="input"
                  value={prefs.schedule_time}
                  disabled={readOnly || !prefs.schedule_enabled}
                  onChange={(e) => patchPrefs({ schedule_time: e.target.value })}
                />
              </div>
            </div>

            <button
              className="btn-primary mt-4 w-full"
              disabled={readOnly || busy !== "" || !prefsDirty}
              onClick={() => void savePrefs()}>
              {busy === "prefs"
                ? "Saving…"
                : prefsDirty
                  ? "Save preferences"
                  : "Preferences saved"}
            </button>
          </section>

          <section className="card" aria-label="RSS sources">
            <div className="flex items-center justify-between gap-2">
              <h2 className="section-title !mb-0">RSS sources</h2>
              <button
                className="btn-ghost !px-3 !py-1.5 text-sm"
                disabled={readOnly || busy !== "" || rss.length === 0}
                onClick={() => void refreshRss()}>
                {busy === "rss-refresh-all" ? "Refreshing…" : "↻ Refresh all"}
              </button>
            </div>
            <p className="mt-1 text-xs text-gray-500">
              Stories from sites you choose can join your feed.
            </p>
            {rssError && (
              <p className="mt-2 text-sm text-red-700 dark:text-red-300">{rssError}</p>
            )}

            {loading && rss.length === 0 ? (
              <p className="mt-3 text-sm text-gray-500">Loading RSS sources…</p>
            ) : rss.length === 0 ? (
              <p className="mt-3 text-sm text-gray-500">
                No RSS sources yet. Add one below.
              </p>
            ) : (
              <ul className="mt-3 grid gap-3">
                {rss.map((f) => (
                  <li key={f.id} className="rounded-md border border-gray-200 p-3 dark:border-slate-700">
                    <p className="truncate text-sm font-medium">{f.name || f.url}</p>
                    <p className="truncate text-xs text-gray-500">{f.url}</p>
                    <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-gray-500">
                      {f.category && <span className="pill">{f.category}</span>}
                      {f.last_refreshed_at && (
                        <span>Refreshed {formatWhen(f.last_refreshed_at)}</span>
                      )}
                    </p>
                    {f.error && (
                      <p className="mt-1 text-xs text-red-700 dark:text-red-300">
                        Last refresh problem: {f.error}
                      </p>
                    )}
                    <div className="mt-2 flex gap-2">
                      <button
                        className="btn-ghost !px-3 !py-1 text-sm"
                        disabled={readOnly || busy !== ""}
                        onClick={() => void refreshRss(f)}>
                        {busy === `rss-refresh:${f.id}` ? "Refreshing…" : "Refresh"}
                      </button>
                      <button
                        className="btn-ghost !px-3 !py-1 text-sm hover:text-red-600"
                        disabled={readOnly || busy !== ""}
                        onClick={() => void deleteRss(f)}>
                        {busy === `rss-delete:${f.id}` ? "Removing…" : "Remove"}
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}

            <div className="mt-4 grid gap-2">
              <div>
                <label className="label" htmlFor="rss-url">RSS link</label>
                <input
                  id="rss-url"
                  className="input"
                  value={rssUrl}
                  disabled={readOnly}
                  placeholder="https://example.com/feed.xml"
                  onChange={(e) => setRssUrl(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") void addRss();
                  }}
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="label" htmlFor="rss-name">Name (optional)</label>
                  <input
                    id="rss-name"
                    className="input"
                    value={rssName}
                    disabled={readOnly}
                    placeholder="My news site"
                    onChange={(e) => setRssName(e.target.value)}
                  />
                </div>
                <div>
                  <label className="label" htmlFor="rss-category">Category (optional)</label>
                  <input
                    id="rss-category"
                    className="input"
                    value={rssCategory}
                    disabled={readOnly}
                    placeholder="News"
                    onChange={(e) => setRssCategory(e.target.value)}
                  />
                </div>
              </div>
              <button
                className="btn-ghost w-full"
                disabled={readOnly || busy !== "" || !rssUrl.trim()}
                onClick={() => void addRss()}>
                {busy === "rss-add" ? "Adding…" : "+ Add RSS source"}
              </button>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

/** Compact dashboard preview: the first few headlines. `onOpen` (when
 * the dashboard passes it) opens the full Feed page. */
export function FeedPreview({
  onOpen,
  limit = 3,
}: {
  onOpen?: () => void;
  limit?: number;
}) {
  const [items, setItems] = useState<FeedItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await feedApi.list();
      setItems(r.items);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="card" aria-label="Feed preview">
      <div className="flex items-center justify-between gap-2">
        <h2 className="section-title !mb-0">📰 Feed</h2>
        {onOpen && (
          <button className="btn-ghost !px-3 !py-1.5 text-sm" onClick={onOpen}>
            Open feed
          </button>
        )}
      </div>
      {loading ? (
        <p className="mt-2 text-sm text-gray-500">Loading your feed…</p>
      ) : error ? (
        <p className="mt-2 text-sm text-red-700 dark:text-red-300">
          Could not load your feed.{" "}
          <button className="underline" onClick={() => void load()}>
            Try again
          </button>
        </p>
      ) : items.length === 0 ? (
        <p className="mt-2 text-sm text-gray-500">
          Nothing here yet. Open Feed and press “Regenerate feed”.
        </p>
      ) : (
        <ul className="mt-2 grid gap-3">
          {items.slice(0, limit).map((item) => (
            <li key={item.id || item.headline}>
              <p className="text-sm font-medium leading-snug">{item.headline}</p>
              <p className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-gray-500">
                {item.category && <span className="pill">{item.category}</span>}
                <OriginPill origin={item.origin} />
                {[item.source, formatWhen(item.published_at)]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
