import { useCallback, useEffect, useRef, useState } from "react";
import {
  agentsCatalog, type AgentsTab, type CatalogAgent,
  type CatalogCategory,
} from "../lib/agentsCatalog";

/** Agents catalog — All / Verified / Public tabs, search, three
 * Featured cards, then categories with counts and a View-all page
 * per category (with its own search). The + button adds the agent
 * as a real AI Employee with its system prompt, skills and tools
 * preset; clicking a card previews it first. Verified agents are
 * written and checked by the Webginet Team; Public agents come
 * from the Marketplace registry and are validated before adding.
 * Original Webginet Team implementation. */

const TABS: { id: AgentsTab; label: string }[] = [
  { id: "all", label: "All" },
  { id: "verified", label: "Verified" },
  { id: "public", label: "Public" },
];

export default function AgentsCatalog(
  { readOnly }: { readOnly: boolean }) {
  const [tab, setTab] = useState<AgentsTab>("all");
  const [query, setQuery] = useState("");
  const [category, setCategory] =
    useState<CatalogCategory | null>(null);
  const [categoryQuery, setCategoryQuery] = useState("");
  const [counts, setCounts] =
    useState({ all: 0, verified: 0, public: 0 });
  const [categories, setCategories] = useState<CatalogCategory[]>([]);
  const [featured, setFeatured] = useState<CatalogAgent[]>([]);
  const [agents, setAgents] = useState<CatalogAgent[]>([]);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [preview, setPreview] = useState<CatalogAgent | null>(null);
  const [toast, setToast] = useState("");
  const toastTimer = useRef<number | undefined>(undefined);

  const showToast = (message: string) => {
    setToast(message);
    window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToast(""), 3500);
  };

  const refresh = useCallback(async () => {
    const data = await agentsCatalog.catalog(
      tab, category ? categoryQuery : query,
      category ? category.id : "");
    setCounts(data.counts);
    setCategories(data.categories);
    setFeatured(data.featured);
    setAgents(data.agents);
    setNote(data.note);
  }, [tab, query, category, categoryQuery]);

  useEffect(() => {
    void refresh().catch((e) => setError((e as Error).message));
  }, [refresh]);

  const add = async (agent: CatalogAgent) => {
    setBusy(agent.id); setError("");
    try {
      const result = await agentsCatalog.add(agent.id);
      showToast(result.message);
      setPreview((current) => current && current.id === agent.id
        ? { ...current, added: true } : current);
      window.dispatchEvent(new Event("localbotz-agents-changed"));
      await refresh().catch(() => undefined);
    } catch (e) {
      setError((e as Error).message);
    } finally { setBusy(""); }
  };

  const openPreview = async (agent: CatalogAgent) => {
    setPreview(agent); setError("");
    try {
      const { agent: detail } = await agentsCatalog.detail(agent.id);
      setPreview(detail);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const card = (agent: CatalogAgent, big = false) => (
    <div key={agent.id} className="card relative cursor-pointer"
      onClick={() => void openPreview(agent)}>
      <button
        className="absolute right-3 top-3 flex h-8 w-8 items-center
          justify-center rounded-full text-lg font-semibold
          disabled:opacity-50"
        style={{
          background: agent.added ? "#16a34a" : agent.avatar.color,
          color: "#fff",
        }}
        disabled={readOnly || busy !== "" || agent.added}
        title={agent.added ? `${agent.name} is in your agents`
          : `Add ${agent.name} to your agents`}
        aria-label={agent.added ? `${agent.name} added`
          : `Add ${agent.name}`}
        onClick={(e) => { e.stopPropagation(); void add(agent); }}>
        {busy === agent.id ? "…" : agent.added ? "✓" : "+"}
      </button>
      <div className="flex items-center gap-3 pr-10">
        <span className="flex h-12 w-12 shrink-0 items-center
          justify-center rounded-2xl text-2xl"
          style={{ background: `${agent.avatar.color}22` }}>
          {agent.avatar.emoji}
        </span>
        <div className="min-w-0">
          <h3 className={`truncate font-semibold
            ${big ? "text-lg" : ""}`}>{agent.name}</h3>
          <p className="text-xs opacity-80">
            {agent.verified ? "✓ Verified · Webginet Team"
              : `Public · by ${agent.author}`}
          </p>
        </div>
      </div>
      <p className="mt-2 text-sm opacity-80">{agent.description}</p>
      <p className="mt-2 text-xs opacity-70">
        {agent.category_label} · {agent.model}
      </p>
    </div>
  );

  const searching = (category ? categoryQuery : query).trim() !== "";

  return (
    <div>
      <h1 className="page-title">Agents</h1>
      <p className="page-sub">
        Ready-made agents for every kind of work. Tap + to add one
        to your agents — it becomes an AI Employee with its own
        prompt, skills and tools preset.
      </p>

      {category ? (
        <>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <button className="btn-ghost"
              onClick={() => { setCategory(null);
                               setCategoryQuery(""); }}>
              ← All agents
            </button>
            <h2 className="text-xl font-semibold">
              {category.icon} {category.label}
            </h2>
            <span className="text-sm opacity-80">
              {agents.length} of {category.count} agents
            </span>
          </div>
          <input className="input mt-3 w-full"
            placeholder={`Search in ${category.label}…`}
            value={categoryQuery}
            onChange={(e) => setCategoryQuery(e.target.value)} />
        </>
      ) : (
        <>
          <div className="mt-4 flex flex-wrap items-center gap-1">
            {TABS.map((t) => (
              <button key={t.id}
                className={tab === t.id ? "btn-primary" : "btn-ghost"}
                onClick={() => setTab(t.id)}>
                {t.label} ({counts[t.id]})
              </button>
            ))}
          </div>
          <input className="input mt-3 w-full"
            placeholder="Search agents by name, job or author…"
            value={query}
            onChange={(e) => setQuery(e.target.value)} />
        </>
      )}

      {error && <div className="card mt-4 border-red-300">
        {error}</div>}

      {!category && !searching && featured.length > 0 && (
        <>
          <h2 className="mt-6 text-lg font-semibold">Featured</h2>
          <div className="mt-3 grid gap-4 md:grid-cols-3">
            {featured.map((agent) => card(agent, true))}
          </div>
        </>
      )}

      {category || searching ? (
        <div className="mt-4 grid gap-4 md:grid-cols-2
          xl:grid-cols-3">
          {agents.length === 0 && (
            <p className="text-sm opacity-80">
              {tab === "public" && !searching
                ? "No public agents yet. Community agents appear "
                  + "here once they are published to the "
                  + "Marketplace registry."
                : "No agents match your search."}
            </p>)}
          {agents.map((agent) => card(agent))}
        </div>
      ) : (
        categories.filter((c) => c.count > 0).map((cat) => (
          <section key={cat.id} className="mt-8">
            <div className="flex items-center gap-2">
              <h2 className="text-lg font-semibold">
                {cat.icon} {cat.label}
              </h2>
              <span className="rounded-full px-2 py-0.5 text-xs"
                style={{ background: `${cat.color}22` }}>
                {cat.count}
              </span>
              <button className="btn-ghost ml-auto"
                onClick={() => { setCategory(cat);
                                 setCategoryQuery(""); }}>
                View all →
              </button>
            </div>
            <div className="mt-3 grid gap-4 md:grid-cols-2
              xl:grid-cols-3">
              {agents.filter((a) => a.category === cat.id)
                .slice(0, 6).map((agent) => card(agent))}
            </div>
          </section>
        ))
      )}

      {!category && !searching && tab !== "public" && (
        <p className="mt-8 text-xs opacity-70">{note}</p>
      )}
      {!category && tab === "public" && agents.length === 0 && (
        <div className="card mt-6">
          <h2 className="font-semibold">No public agents yet</h2>
          <p className="mt-1 text-sm opacity-80">
            Public agents are community agents from the Marketplace
            registry, shown with their author and validated
            (manifest, checksum, safety scan) before you add them.
            Publish your own from the Marketplace page.
          </p>
        </div>
      )}

      {preview && (
        <div className="fixed inset-0 z-50 flex items-center
          justify-center bg-black/50 p-4"
          onClick={() => setPreview(null)}>
          <div className="card max-h-[90vh] w-full max-w-2xl
            overflow-y-auto"
            onClick={(e) => e.stopPropagation()}>
            <div className="flex items-start gap-3">
              <span className="flex h-14 w-14 shrink-0 items-center
                justify-center rounded-2xl text-3xl"
                style={{ background: `${preview.avatar.color}22` }}>
                {preview.avatar.emoji}
              </span>
              <div className="min-w-0 flex-1">
                <h2 className="text-xl font-semibold">
                  {preview.name}</h2>
                <p className="text-sm opacity-80">
                  {preview.description}</p>
                <p className="mt-1 text-xs opacity-70">
                  {preview.verified
                    ? "✓ Verified by the Webginet Team"
                    : `Public · by ${preview.author}`}
                  {" "}· {preview.category_label} · {preview.model}
                  {preview.version ? ` · v${preview.version}` : ""}
                </p>
              </div>
              <button className="btn-ghost"
                onClick={() => setPreview(null)}>✕</button>
            </div>
            <h3 className="mt-4 font-semibold">Skills preset</h3>
            <p className="mt-1 flex flex-wrap gap-1">
              {preview.skills.map((skill) => (
                <span key={skill} className="rounded-full px-2
                  py-0.5 text-xs"
                  style={{ background: `${preview.avatar.color}22` }}>
                  {skill}
                </span>))}
            </p>
            <h3 className="mt-4 font-semibold">Tools preset</h3>
            <p className="mt-1 flex flex-wrap gap-1">
              {preview.tools.map((tool) => (
                <span key={tool} className="rounded-full bg-black/5
                  px-2 py-0.5 text-xs dark:bg-white/10">
                  {tool}
                </span>))}
            </p>
            {preview.planner && (
              <>
                <h3 className="mt-4 font-semibold">
                  🗂️ Planner role</h3>
                <p className="mt-1 text-sm opacity-80">
                  Works in Planner pages and databases. Starter
                  templates: {(preview.planner_templates ?? [])
                    .map((t) => t.name).join(", ") || "—"}.
                </p>
              </>
            )}
            <h3 className="mt-4 font-semibold">System prompt</h3>
            <pre className="mt-1 whitespace-pre-wrap rounded-lg
              bg-black/5 p-3 text-xs leading-relaxed
              dark:bg-white/10">
              {preview.system_prompt ?? "Loading preview…"}
            </pre>
            <div className="mt-4 flex gap-2">
              <button className="btn-primary"
                disabled={readOnly || busy !== "" || preview.added}
                onClick={() => void add(preview)}>
                {preview.added ? "✓ In your agents"
                  : busy === preview.id ? "Adding…"
                  : `+ Add ${preview.name} to your agents`}
              </button>
              <button className="btn-ghost"
                onClick={() => setPreview(null)}>Close</button>
            </div>
          </div>
        </div>
      )}

      {toast && (
        <div className="fixed bottom-6 left-1/2 z-[60]
          -translate-x-1/2 rounded-full bg-emerald-600 px-5 py-2.5
          text-sm font-medium text-white shadow-lg" role="status">
          ✓ {toast}
        </div>
      )}
    </div>
  );
}
