import { useEffect, useMemo, useState } from "react";
import { Page } from "./common";
import {
  filterForRole,
  loadCatalog,
  modelName,
  recommend,
  serviceModels,
  type CatalogEntry,
  type OverrideMode,
  type ServiceModelConfig,
  type ServiceModelState,
  type ServiceRole,
} from "../../lib/serviceModels";

/**
 * Settings > Service model — which model does which job.
 * Main (quality), Flash (frequent), Acceptance (vision only,
 * reads screenshot evidence), Memory embedding (semantic search).
 * Advanced expands per-task overrides: follow Main / follow
 * Flash / off / a specific model.
 */
/** Backend also reports honest wiring status per task. */
type TaskWithActivity = ServiceModelState["tasks"][number] & {
  active?: boolean;
  used_by?: string;
};

export default function ServiceModel() {
  const [state, setState] = useState<ServiceModelState | null>(null);
  const [catalog, setCatalog] = useState<CatalogEntry[]>([]);
  const [config, setConfig] = useState<ServiceModelConfig | null>(null);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [verifyGoal, setVerifyGoal] = useState("");
  const [verifyEvidence, setVerifyEvidence] = useState("");
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [verifyResult, setVerifyResult] = useState<{
    verdict: string;
    reasons: string[];
    model: string;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const [loaded, models] = await Promise.all([
          serviceModels.get(),
          loadCatalog(),
        ]);
        if (cancelled) return;
        setState(loaded);
        setConfig(loaded.config);
        setCatalog(models);
      } catch (e) {
        if (!cancelled)
          setError(
            e instanceof Error ? e.message : "Could not load settings.",
          );
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const recommended = useMemo(() => {
    const out = {} as Record<ServiceRole, string>;
    for (const role of ["main", "flash", "acceptance", "embedding"] as const)
      out[role] = recommend(catalog, role);
    return out;
  }, [catalog]);

  if (error)
    return (
      <Page title="Service model">
        <div className="card text-sm text-red-600">{error}</div>
      </Page>
    );
  if (!state || !config)
    return (
      <Page title="Service model">
        <div className="card text-sm text-gray-500">Loading…</div>
      </Page>
    );

  const save = async (next: ServiceModelConfig) => {
    setConfig(next);
    setStatus("Saving…");
    try {
      const saved = await serviceModels.save(next);
      setState(saved);
      setConfig(saved.config);
      const hubErrors = saved.hub?.errors || [];
      setStatus(
        hubErrors.length
          ? `Saved. ${hubErrors.join(" ")}`
          : "Saved — hub aliases updated.",
      );
    } catch (e) {
      setStatus(
        e instanceof Error ? `Save failed: ${e.message}` : "Save failed.",
      );
    }
  };

  const setRole = (role: ServiceRole, value: string) =>
    void save({ ...config, [role]: value });

  const setOverride = (
    taskId: string,
    mode: OverrideMode | "default",
    model?: string,
  ) => {
    const overrides = { ...config.overrides };
    if (mode === "default") delete overrides[taskId];
    else
      overrides[taskId] =
        mode === "specific"
          ? { mode, model: model || config.main }
          : { mode };
    void save({ ...config, overrides });
  };

  const runVerify = async () => {
    setVerifyBusy(true);
    setVerifyResult(null);
    try {
      const result = await serviceModels.verify(
        verifyGoal.trim(),
        verifyEvidence.trim(),
      );
      setVerifyResult(result);
    } catch (e) {
      setVerifyResult({
        verdict: "uncertain",
        reasons: [
          e instanceof Error ? e.message : "Verification failed.",
        ],
        model: "",
      });
    } finally {
      setVerifyBusy(false);
    }
  };

  const picker = (role: ServiceRole, value: string, onChange: (v: string) => void) => {
    const options = filterForRole(catalog, role);
    const known = options.some((o) => o.value === value);
    return (
      <select
        className="input max-w-xs"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        aria-label={`${role} model`}
      >
        <option value="">Off / not set</option>
        {!known && value && (
          <option value={value}>{modelName(value)} (current)</option>
        )}
        {options.map((o) => (
          <option key={o.value} value={o.value}>
            {o.label} — {o.provider}
            {recommended[role] === o.value ? " · System recommended" : ""}
          </option>
        ))}
      </select>
    );
  };

  return (
    <Page
      title="Service model"
      sub="Which model does which job inside LocalBotz. Picks come from your configured providers and local models."
    >
      {state.roles.map((role) => {
        const value = config[role.id];
        const tasks = state.tasks.filter((t) => t.role === role.id);
        const isOpen = Boolean(expanded[role.id]);
        return (
          <div key={role.id} className="space-y-2">
            <div>
              <h2 className="text-base font-bold">{role.label}</h2>
              <p className="text-xs text-gray-500">{role.hint}</p>
            </div>
            <div className="card space-y-3">
              <div className="flex items-center justify-between gap-4">
                <div className="text-sm font-medium">Model</div>
                <div className="flex items-center gap-2">
                  {value && recommended[role.id] === value && (
                    <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-xs text-emerald-700 dark:bg-emerald-900 dark:text-emerald-200">
                      System recommended
                    </span>
                  )}
                  {picker(role.id, value, (v) => setRole(role.id, v))}
                </div>
              </div>
              <p className="text-xs text-gray-500">
                {state.cost_notes[role.id]}
              </p>
              {role.id === "acceptance" && (
                <>
                  <p className="text-xs text-gray-500">
                    Only vision models are listed, because acceptance
                    reads screenshot evidence of task and goal
                    completion.
                  </p>
                  <div className="space-y-2 border-t border-gray-100 pt-3 dark:border-slate-700">
                    <div className="text-sm font-medium">
                      Check a task or goal
                    </div>
                    <p className="text-xs text-gray-500">
                      Runs the acceptance model on the goal and
                      evidence you paste here. This is a manual
                      check — tasks are not auto-verified on
                      completion yet.
                    </p>
                    <input
                      className="input w-full"
                      placeholder="Goal, e.g. Quotation PDF sent to client"
                      value={verifyGoal}
                      onChange={(e) => setVerifyGoal(e.target.value)}
                      aria-label="Goal to verify"
                    />
                    <textarea
                      className="input w-full"
                      rows={3}
                      placeholder="Evidence: what was done, test results, links…"
                      value={verifyEvidence}
                      onChange={(e) =>
                        setVerifyEvidence(e.target.value)
                      }
                      aria-label="Evidence"
                    />
                    <button
                      className="btn-primary"
                      disabled={verifyBusy || !verifyGoal.trim()}
                      onClick={() => void runVerify()}
                    >
                      {verifyBusy
                        ? "Checking…"
                        : "Verify with acceptance model"}
                    </button>
                    {verifyResult && (
                      <div className="rounded-md bg-gray-50 px-3 py-2 text-sm dark:bg-slate-800">
                        <span className="font-semibold capitalize">
                          {verifyResult.verdict}
                        </span>
                        {verifyResult.model && (
                          <span className="text-gray-500">
                            {" "}
                            · {modelName(verifyResult.model)}
                          </span>
                        )}
                        <ul className="mt-1 list-disc pl-5 text-xs text-gray-600 dark:text-gray-300">
                          {verifyResult.reasons.map((r, i) => (
                            <li key={i}>{r}</li>
                          ))}
                        </ul>
                      </div>
                    )}
                  </div>
                </>
              )}
              {role.id === "embedding" && (
                <p className="text-xs text-gray-500">
                  Used by Agent Memory semantic search through the
                  hub embeddings route. Leave off to search by
                  keywords only.
                </p>
              )}
              {tasks.length > 0 && (
                <div className="border-t border-gray-100 pt-2 dark:border-slate-700">
                  <button
                    className="flex w-full items-center justify-between text-sm"
                    onClick={() =>
                      setExpanded({ ...expanded, [role.id]: !isOpen })
                    }
                  >
                    <span>
                      <span className="font-medium">Advanced</span>{" "}
                      <span className="text-gray-500">
                        {state.advanced[role.id]}
                      </span>
                    </span>
                    <span>{isOpen ? "Collapse ⌃" : "Expand ⌄"}</span>
                  </button>
                  {isOpen && (
                    <div className="mt-3 space-y-2">
                      {(tasks as TaskWithActivity[]).map((task) => {
                        const override = config.overrides[task.id];
                        const mode = override?.mode || "default";
                        const resolved = state.resolved[task.id];
                        return (
                          <div
                            key={task.id}
                            className="flex flex-wrap items-center justify-between gap-2"
                          >
                            <div className="text-sm">
                              {task.label}
                              <span className="ml-2 text-xs text-gray-400">
                                {resolved?.enabled
                                  ? `→ ${modelName(resolved.model)}`
                                  : "→ off"}
                              </span>
                              {task.active ? (
                                <span className="ml-2 rounded-full bg-emerald-100 px-2 py-0.5 text-xs text-emerald-700 dark:bg-emerald-900 dark:text-emerald-200">
                                  Active
                                </span>
                              ) : (
                                <span className="ml-2 rounded-full bg-amber-100 px-2 py-0.5 text-xs text-amber-800 dark:bg-amber-900 dark:text-amber-200">
                                  Not yet active
                                </span>
                              )}
                              {task.used_by && (
                                <div className="text-xs text-gray-500">
                                  {task.used_by}
                                  {!task.active &&
                                    " Your choice here is saved for when it is wired."}
                                </div>
                              )}
                            </div>
                            <div className="flex items-center gap-2">
                              <select
                                className="input"
                                value={mode}
                                aria-label={`${task.label} override`}
                                onChange={(e) =>
                                  setOverride(
                                    task.id,
                                    e.target.value as OverrideMode | "default",
                                    override?.model,
                                  )
                                }
                              >
                                <option value="default">
                                  Follow{" "}
                                  {task.role === "main"
                                    ? "Main model"
                                    : "Flash model"}{" "}
                                  (default)
                                </option>
                                <option value="follow-main">
                                  Follow Main model
                                </option>
                                <option value="follow-flash">
                                  Follow Flash model
                                </option>
                                <option value="specific">
                                  Specific model…
                                </option>
                                <option value="off">Off</option>
                              </select>
                              {mode === "specific" &&
                                picker(
                                  task.role,
                                  override?.model || "",
                                  (v) =>
                                    setOverride(task.id, "specific", v),
                                )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </div>
          </div>
        );
      })}
      {status && <p className="text-xs text-gray-500">{status}</p>}
    </Page>
  );
}
