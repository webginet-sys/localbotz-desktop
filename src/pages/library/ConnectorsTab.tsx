import { useCallback, useEffect, useState } from "react";
import type { LicenseState } from "../../lib/types";
import { library, type Connector } from "../../lib/libraryConnectors";

const CATEGORIES = [
  "All",
  "Featured",
  "Messaging",
  "Development",
  "Infrastructure",
  "Payments",
  "Web",
] as const;

function statusClass(status: Connector["status"]): string {
  if (status === "Connected") return "pill";
  if (status === "Saved, not checked") return "pill warn";
  return "pill bad";
}

export default function ConnectorsTab({
  readOnly,
}: {
  license: LicenseState;
  readOnly: boolean;
}) {
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [category, setCategory] = useState<(typeof CATEGORIES)[number]>("All");
  const [open, setOpen] = useState<string | null>(null);
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const res = await library.listConnectors();
      setConnectors(res.connectors);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not load connectors.");
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const openForm = (c: Connector) => {
    setOpen(c.name);
    setError("");
    setNotice("");
    // Pre-fill the saved non-secret values; secrets are never
    // returned, so their fields start empty.
    setValues({ ...c.config });
  };

  const save = async (c: Connector) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await library.saveConnector(c.name, values);
      setConnectors((prev) => prev.map((x) => (x.name === c.name ? saved : x)));
      setNotice(`${c.label} saved. Status: ${saved.status}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save.");
    } finally {
      setBusy(false);
    }
  };

  const test = async (c: Connector) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const out = await library.testConnector(c.name);
      setConnectors((prev) => prev.map((x) => (x.name === c.name ? out : x)));
      if (out.error) setError(out.error);
      else if (out.note) setNotice(out.note);
      else setNotice(`${c.label}: ${out.status}.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not test.");
    } finally {
      setBusy(false);
    }
  };

  const remove = async (c: Connector) => {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await library.deleteConnector(c.name);
      setOpen(null);
      await refresh();
      setNotice(`${c.label} removed.`);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not remove.");
    } finally {
      setBusy(false);
    }
  };

  const shown =
    category === "All"
      ? connectors
      : connectors.filter((c) => c.category === category);

  if (!loaded) return <p className="page-sub">Loading connectors…</p>;

  return (
    <div>
      <p className="page-sub">
        Connect a service once and your bots can use it. Tokens are kept in
        the OS keychain, never in the database.
      </p>

      <div className="mt-4 flex flex-wrap gap-2">
        {CATEGORIES.map((cat) => (
          <button
            key={cat}
            type="button"
            onClick={() => setCategory(cat)}
            className={`rounded-full border px-3 py-1 text-sm ${
              category === cat
                ? "border-teal-700 bg-teal-50 font-medium text-teal-700 dark:bg-teal-950 dark:text-teal-300"
                : "border-gray-200 dark:border-slate-700"
            }`}
          >
            {cat}
          </button>
        ))}
      </div>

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

      <div className="mt-4 grid gap-3 md:grid-cols-2">
        {shown.map((c) => (
          <div key={c.name} className="card">
            <div className="flex items-start justify-between gap-2">
              <div>
                <h3 className="font-semibold">{c.label}</h3>
                <p className="text-sm text-gray-500">{c.note}</p>
                <p className="mt-1 text-xs text-gray-400">{c.category}</p>
              </div>
              <span className={statusClass(c.status)}>{c.status}</span>
            </div>

            {open === c.name ? (
              <div className="mt-3 space-y-3">
                {c.fields.map((f) => (
                  <div key={f.key}>
                    <label className="label" htmlFor={`conn-${c.name}-${f.key}`}>
                      {f.label}
                      {f.optional ? " (optional)" : ""}
                    </label>
                    <input
                      id={`conn-${c.name}-${f.key}`}
                      className="input"
                      type={f.secret ? "password" : "text"}
                      autoComplete="off"
                      value={values[f.key] ?? ""}
                      placeholder={f.secret ? "Saved — enter a new value to replace it" : ""}
                      disabled={readOnly || busy}
                      onChange={(e) =>
                        setValues((v) => ({ ...v, [f.key]: e.target.value }))
                      }
                    />
                  </div>
                ))}
                <div className="flex flex-wrap gap-2">
                  <button className="btn-primary" disabled={readOnly || busy} onClick={() => void save(c)}>
                    {busy ? "Saving…" : "Save"}
                  </button>
                  <button className="btn-ghost" disabled={readOnly || busy} onClick={() => void test(c)}>
                    Test connection
                  </button>
                  {c.has_config && (
                    <button
                      className="btn-ghost hover:text-red-600"
                      disabled={readOnly || busy}
                      onClick={() => void remove(c)}
                    >
                      Remove
                    </button>
                  )}
                  <button className="btn-ghost" disabled={busy} onClick={() => setOpen(null)}>
                    Close
                  </button>
                </div>
                {c.status === "Saved, not checked" && c.has_config && (
                  <p className="text-xs text-gray-500">
                    Saved but not verified — only GitHub and Slack have a live
                    check. The rest are stored and used as-is.
                  </p>
                )}
              </div>
            ) : (
              <button
                className="btn-ghost mt-3 !py-1.5 text-sm"
                disabled={readOnly}
                onClick={() => openForm(c)}
              >
                {c.has_config ? "Edit settings" : "Add"}
              </button>
            )}
          </div>
        ))}
      </div>
      {shown.length === 0 && (
        <p className="page-sub mt-4">No connectors in this category.</p>
      )}
    </div>
  );
}
