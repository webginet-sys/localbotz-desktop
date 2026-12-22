import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ideasApi,
  originLabel,
  type Idea,
} from "../lib/feedIdeas";
import { profileApi } from "../lib/profile";

/** Ideas — small, useful next steps for your work. Brainstorm with a
 * prompt, quick-add your own, then Run one, Save it for later, ask for
 * More like this, or Dismiss it. Cards say honestly whether AI made
 * them or they are basic picks made without AI. */

function OriginPill({ origin }: { origin: string }) {
  const label = originLabel(origin);
  if (!label) return null;
  const basic = label.startsWith("Basic");
  return <span className={`pill${basic ? " warn" : ""}`}>{label}</span>;
}

function IdeaCard({
  idea,
  readOnly,
  busy,
  onRun,
  onSave,
  onDismiss,
  onMore,
}: {
  idea: Idea;
  readOnly: boolean;
  busy: string;
  onRun: (idea: Idea) => void;
  onSave: (idea: Idea) => void;
  onDismiss: (idea: Idea) => void;
  onMore: (idea: Idea) => void;
}) {
  const running = idea.status === "running";
  return (
    <article className="card">
      <div className="flex flex-wrap items-center gap-2">
        {idea.category && <span className="pill">{idea.category}</span>}
        <OriginPill origin={idea.origin} />
        {idea.saved && <span className="pill">✓ Saved</span>}
        {running && <span className="pill">Running…</span>}
      </div>
      <h3 className="mt-2 text-base font-semibold leading-snug">{idea.title}</h3>
      {idea.why && (
        <p className="mt-1 text-sm leading-relaxed text-gray-600 dark:text-slate-300">
          <span className="font-medium">Why: </span>
          {idea.why}
        </p>
      )}
      {(idea.effort || idea.impact) && (
        <p className="mt-2 flex flex-wrap gap-2 text-xs text-gray-500">
          {idea.effort && (
            <span className="pill">Effort: {idea.effort}</span>
          )}
          {idea.impact && (
            <span className="pill">Impact: {idea.impact}</span>
          )}
        </p>
      )}
      {idea.steps.length > 0 && (
        <ol className="mt-2 list-decimal space-y-1 pl-5 text-sm text-gray-600 dark:text-slate-300">
          {idea.steps.map((step, i) => (
            <li key={`${i}-${step}`}>{step}</li>
          ))}
        </ol>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        <button
          className="btn-primary !px-3 !py-1.5 text-sm"
          disabled={readOnly || busy !== "" || running}
          onClick={() => onRun(idea)}>
          {busy === `${idea.id}:run` ? "Starting…" : "▶ Run"}
        </button>
        <button
          className="btn-ghost !px-3 !py-1.5 text-sm"
          disabled={readOnly || busy !== "" || idea.saved}
          onClick={() => onSave(idea)}>
          {busy === `${idea.id}:save`
            ? "Saving…"
            : idea.saved
              ? "✓ Saved"
              : "Save"}
        </button>
        <button
          className="btn-ghost !px-3 !py-1.5 text-sm"
          disabled={readOnly || busy !== ""}
          onClick={() => onMore(idea)}>
          {busy === `${idea.id}:more` ? "Thinking…" : "More like this"}
        </button>
        <button
          className="btn-ghost !px-3 !py-1.5 text-sm hover:text-red-600"
          disabled={readOnly || busy !== ""}
          onClick={() => onDismiss(idea)}>
          {busy === `${idea.id}:dismiss` ? "Removing…" : "Dismiss"}
        </button>
      </div>
    </article>
  );
}

/** Merge fresh ideas in front, dropping duplicates by id or title. */
function mergeIdeas(current: Idea[], fresh: Idea[]): Idea[] {
  const seen = new Set<string>();
  const out: Idea[] = [];
  for (const idea of [...fresh, ...current]) {
    const key = idea.id || idea.title.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(idea);
  }
  return out;
}

export default function Ideas({ readOnly }: { readOnly: boolean }) {
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [generatedBy, setGeneratedBy] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState("");
  const [category, setCategory] = useState("All");
  const [savedOnly, setSavedOnly] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [quickTitle, setQuickTitle] = useState("");
  const [quickCategory, setQuickCategory] = useState("");
  // Interest categories from Settings > Profile, shown first.
  const [preferred, setPreferred] = useState<string[]>([]);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const r = await ideasApi.list();
      setIdeas(r.ideas);
      setGeneratedBy(r.generatedBy);
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
    profileApi
      .personalisation()
      .then((r) => setPreferred(r.personalisation.ideas_categories))
      .catch(() => setPreferred([]));
  }, [refresh]);

  const categories = useMemo(
    () => ["All", ...new Set(ideas.map((i) => i.category).filter(Boolean))],
    [ideas],
  );
  const visible = ideas
    .filter(
      (i) =>
        (category === "All" || i.category === category) &&
        (!savedOnly || i.saved),
    )
    .sort(
      (a, b) =>
        Number(preferred.includes(b.category)) -
        Number(preferred.includes(a.category)),
    );

  const brainstorm = async () => {
    setBusy("generate");
    setError("");
    setNotice("");
    try {
      const r = await ideasApi.generate(prompt);
      if (r.ideas.length > 0) {
        setIdeas((list) => mergeIdeas(list, r.ideas));
        if (r.generatedBy) setGeneratedBy(r.generatedBy);
        setCategory("All");
        setSavedOnly(false);
        setNotice(
          r.message ||
            `Added ${r.ideas.length} new idea${r.ideas.length === 1 ? "" : "s"}.`,
        );
      } else {
        await refresh();
        setNotice(r.message || "No new ideas this time. Try a different prompt.");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const quickAdd = async () => {
    if (!quickTitle.trim()) return;
    setBusy("create");
    setError("");
    try {
      const idea = await ideasApi.create({
        title: quickTitle,
        category: quickCategory,
      });
      if (idea.id || idea.title !== "Untitled idea") {
        setIdeas((list) => mergeIdeas(list, [idea]));
      } else {
        await refresh();
      }
      setQuickTitle("");
      setQuickCategory("");
      setCategory("All");
      setSavedOnly(false);
      setNotice("Idea added.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const run = async (idea: Idea) => {
    setBusy(`${idea.id}:run`);
    setError("");
    try {
      const r = await ideasApi.run(idea.id);
      setIdeas((list) =>
        list.map((i) =>
          i.id === idea.id ? { ...i, status: "running", saved: true } : i,
        ),
      );
      setNotice(
        r.sessionId
          ? `${r.message} (Chat session ${r.sessionId} is ready in Sessions.)`
          : r.message,
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const save = async (idea: Idea) => {
    setBusy(`${idea.id}:save`);
    setError("");
    try {
      const r = await ideasApi.save(idea.id);
      setIdeas((list) =>
        list.map((i) => (i.id === idea.id ? { ...i, saved: true } : i)),
      );
      setNotice(r.message);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const dismiss = async (idea: Idea) => {
    setBusy(`${idea.id}:dismiss`);
    setError("");
    try {
      await ideasApi.dismiss(idea.id);
      setIdeas((list) => list.filter((i) => i.id !== idea.id));
      setNotice("Idea removed.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const more = async (idea: Idea) => {
    setBusy(`${idea.id}:more`);
    setError("");
    try {
      const r = await ideasApi.more(idea.id);
      if (r.ideas.length > 0) {
        setIdeas((list) => mergeIdeas(list, r.ideas));
        setCategory("All");
        setSavedOnly(false);
        setNotice(
          r.message ||
            `Added ${r.ideas.length} more idea${r.ideas.length === 1 ? "" : "s"} like “${idea.title}”.`,
        );
      } else {
        setNotice(r.message || "No more ideas like that right now.");
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  const listLabel = originLabel(generatedBy);

  return (
    <div className="mx-auto max-w-6xl px-6 py-8">
      <h1 className="page-title">💡 Ideas</h1>
      <p className="page-sub">
        Small, useful next steps. Run one now, save it for later, or ask for
        more like it.
        {listLabel && (
          <>
            {" "}
            <span className="pill">{listLabel}</span>
          </>
        )}
      </p>

      {readOnly && (
        <p className="mt-4 rounded-md bg-amber-50 px-4 py-2 text-sm text-amber-900 dark:bg-amber-950 dark:text-amber-100">
          Read-only mode — you can read ideas, but changes need an active
          licence.
        </p>
      )}
      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-4 py-3 text-sm text-red-800 dark:bg-red-950 dark:text-red-100">
          Something went wrong: {error}{" "}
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

      <div className="mt-4 grid items-start gap-4 lg:grid-cols-2">
        <section className="card" aria-label="Brainstorm">
          <h2 className="section-title">Brainstorm</h2>
          <label className="label" htmlFor="ideas-prompt">
            What should we think about?
          </label>
          <textarea
            id="ideas-prompt"
            className="input"
            rows={3}
            value={prompt}
            disabled={readOnly}
            placeholder="e.g. Ways to get more customers for my CCTV business this month"
            onChange={(e) => setPrompt(e.target.value)}
          />
          <button
            className="btn-primary mt-3"
            disabled={readOnly || busy !== ""}
            onClick={() => void brainstorm()}>
            {busy === "generate"
              ? "Thinking of ideas…"
              : prompt.trim()
                ? "💡 Brainstorm ideas"
                : "💡 Give me ideas"}
          </button>
          <p className="mt-2 text-xs text-gray-500">
            Leave the box empty for ideas based on your recent work.
          </p>
        </section>

        <section className="card" aria-label="Quick add an idea">
          <h2 className="section-title">Quick-add your own idea</h2>
          <label className="label" htmlFor="ideas-quick-title">
            Idea
          </label>
          <input
            id="ideas-quick-title"
            className="input"
            value={quickTitle}
            disabled={readOnly}
            placeholder="e.g. Call last month's clients for feedback"
            onChange={(e) => setQuickTitle(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void quickAdd();
            }}
          />
          <label className="label mt-3" htmlFor="ideas-quick-category">
            Category (optional)
          </label>
          <input
            id="ideas-quick-category"
            className="input"
            value={quickCategory}
            disabled={readOnly}
            placeholder="e.g. Marketing"
            onChange={(e) => setQuickCategory(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") void quickAdd();
            }}
          />
          <button
            className="btn-ghost mt-3"
            disabled={readOnly || busy !== "" || !quickTitle.trim()}
            onClick={() => void quickAdd()}>
            {busy === "create" ? "Adding…" : "+ Add idea"}
          </button>
        </section>
      </div>

      <div className="mt-5 flex flex-wrap items-center gap-2">
        <div className="flex flex-wrap gap-2" role="group" aria-label="Filter by category">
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
        <label className="ml-auto flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={savedOnly}
            onChange={(e) => setSavedOnly(e.target.checked)}
          />
          Saved only
        </label>
      </div>

      <div className="mt-4">
        {loading && ideas.length === 0 ? (
          <p className="card text-sm text-gray-500">Loading your ideas…</p>
        ) : visible.length === 0 ? (
          <div className="card text-sm text-gray-500">
            <p className="font-medium text-gray-700 dark:text-slate-200">
              {ideas.length === 0
                ? "No ideas yet."
                : "No ideas match this filter."}
            </p>
            <p className="mt-1">
              {ideas.length === 0
                ? "Press “Give me ideas” above, or quick-add one of your own."
                : savedOnly
                  ? "Save an idea first, or turn off “Saved only”."
                  : "Pick another category, or brainstorm some new ideas."}
            </p>
          </div>
        ) : (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {visible.map((idea) => (
              <IdeaCard
                key={idea.id || idea.title}
                idea={idea}
                readOnly={readOnly}
                busy={busy}
                onRun={(i) => void run(i)}
                onSave={(i) => void save(i)}
                onDismiss={(i) => void dismiss(i)}
                onMore={(i) => void more(i)}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/** Compact dashboard preview: the first few idea titles. `onOpen`
 * (when the dashboard passes it) opens the full Ideas page. */
export function IdeasPreview({
  onOpen,
  limit = 3,
}: {
  onOpen?: () => void;
  limit?: number;
}) {
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const r = await ideasApi.list();
      setIdeas(r.ideas);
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
    <section className="card" aria-label="Ideas preview">
      <div className="flex items-center justify-between gap-2">
        <h2 className="section-title !mb-0">💡 Ideas</h2>
        {onOpen && (
          <button className="btn-ghost !px-3 !py-1.5 text-sm" onClick={onOpen}>
            Open ideas
          </button>
        )}
      </div>
      {loading ? (
        <p className="mt-2 text-sm text-gray-500">Loading your ideas…</p>
      ) : error ? (
        <p className="mt-2 text-sm text-red-700 dark:text-red-300">
          Could not load your ideas.{" "}
          <button className="underline" onClick={() => void load()}>
            Try again
          </button>
        </p>
      ) : ideas.length === 0 ? (
        <p className="mt-2 text-sm text-gray-500">
          No ideas yet. Open Ideas and press “Give me ideas”.
        </p>
      ) : (
        <ul className="mt-2 grid gap-3">
          {ideas.slice(0, limit).map((idea) => (
            <li key={idea.id || idea.title}>
              <p className="text-sm font-medium leading-snug">{idea.title}</p>
              <p className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-gray-500">
                {idea.category && <span className="pill">{idea.category}</span>}
                <OriginPill origin={idea.origin} />
                {idea.effort && <span>Effort: {idea.effort}</span>}
                {idea.impact && <span>Impact: {idea.impact}</span>}
              </p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
