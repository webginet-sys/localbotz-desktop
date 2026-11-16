import { useEffect, useMemo, useState } from "react";
import { sidecar } from "../lib/sidecar";

export interface ModelOption {
  id: string;
  label: string;
  source: "local" | "cloud";
  note?: string;
  disabled?: boolean;
}

const CLOUD_PROVIDERS = [
  { id: "deepseek", label: "DeepSeek" },
  { id: "claude", label: "Claude" },
  { id: "openai", label: "OpenAI" },
  { id: "gemini", label: "Google Gemini" },
  { id: "openrouter", label: "OpenRouter" },
  { id: "other", label: "Other (OpenAI-compatible)" },
];

/** Model picker: App default on top, then local Ollama models, then
 * AirLLM models (only ones actually on disk, each with its size),
 * then cloud models. A cloud model only appears as selectable when
 * its key is saved; without a key it shows "key not saved" and opens
 * Settings → Models. Never invents a model — when Ollama is not
 * running it says so plainly, and when AirLLM is not installed it
 * says that too. */
export default function ModelPicker({
  value,
  onChange,
  onConfigureProviders,
}: {
  value: string;
  onChange: (id: string) => void;
  onConfigureProviders: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [ollamaModels, setOllamaModels] = useState<string[] | null>(null);
  const [resolvedDefault, setResolvedDefault] = useState<string | null>(null);
  const [airllmInstalled, setAirllmInstalled] = useState<boolean | null>(null);
  const [airllmModels, setAirllmModels] = useState<{ repo_id: string; size: number }[]>([]);
  const [savedKeys, setSavedKeys] = useState<Record<string, boolean>>({});

  useEffect(() => {
    let cancelled = false;
    sidecar
      .ollamaModels()
      .then((data) => {
        if (cancelled) return;
        setOllamaModels(data.running ? data.models.map((m) => m.name) : null);
        setResolvedDefault(data.resolved_default ?? null);
      })
      .catch(() => {
        if (!cancelled) setOllamaModels(null);
      });
    sidecar
      .airllmModels()
      .then((data) => {
        if (cancelled) return;
        setAirllmInstalled(data.installed);
        setAirllmModels(data.models.map((m) => ({ repo_id: m.repo_id, size: m.size })));
      })
      .catch(() => {
        if (!cancelled) setAirllmInstalled(false);
      });
    Promise.all(
      CLOUD_PROVIDERS.map((p) =>
        sidecar
          .secretPresent(p.id)
          .then((r) => [p.id, r.present] as const)
          .catch(() => [p.id, false] as const),
      ),
    ).then((pairs) => {
      if (!cancelled) setSavedKeys(Object.fromEntries(pairs));
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const formatSize = (size: number) =>
    size >= 1024 ** 3 ? `${(size / 1024 ** 3).toFixed(1)} GB` : `${(size / 1024 ** 2).toFixed(0)} MB`;

  const options: ModelOption[] = useMemo(
    () => [
      {
        id: "app-default",
        label: "App default",
        source: "local",
        note: resolvedDefault
          ? `Router picks per step — now ${resolvedDefault}`
          : "Router picks per step",
      },
      ...(ollamaModels ?? []).map((m) => ({
        id: `ollama:${m}`,
        label: m,
        source: "local" as const,
        note: "Ollama · local",
      })),
      ...(airllmInstalled === false
        ? [
            {
              id: "airllm:not-installed",
              label: "AirLLM — not installed",
              source: "local" as const,
              note: "big models on a weak PC",
              disabled: true,
            },
          ]
        : airllmModels.map((m) => ({
            id: `airllm:${m.repo_id}`,
            label: m.repo_id,
            source: "local" as const,
            note: `AirLLM · local · ${formatSize(m.size)}`,
          }))),
      ...CLOUD_PROVIDERS.map((p) =>
        savedKeys[p.id]
          ? {
              id: `cloud:${p.id}`,
              label: `${p.label} (saved key)`,
              source: "cloud" as const,
              note: "Your own key — cloud chat arrives in a later milestone",
            }
          : {
              id: `cloud:${p.id}`,
              label: p.label,
              source: "cloud" as const,
              note: "key not saved",
              disabled: true,
            },
      ),
    ],
    [ollamaModels, resolvedDefault, airllmInstalled, airllmModels, savedKeys],
  );

  const filtered = options.filter((o) =>
    o.label.toLowerCase().includes(query.trim().toLowerCase()),
  );
  const selected = options.find((o) => o.id === value) ?? options[0];

  return (
    <div className="relative">
      <button
        className="btn-ghost flex items-center gap-2 !py-1.5 text-sm"
        onClick={() => setOpen((v) => !v)}
        aria-label="Choose model"
      >
        <span>▾</span> {selected.label}
      </button>
      {open && (
        <div className="card absolute left-0 top-full z-20 mt-1 w-80 !p-2 shadow-lg">
          <input
            className="input mb-2"
            placeholder="Search models…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            aria-label="Search models"
          />
          {filtered.map((o) => (
            <button
              key={o.id}
              className="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-sm hover:bg-teal-50 disabled:opacity-60 dark:hover:bg-teal-950"
              disabled={o.disabled}
              onClick={() => {
                if (o.disabled) {
                  setOpen(false);
                  onConfigureProviders();
                  return;
                }
                onChange(o.id);
                setOpen(false);
              }}
              title={o.disabled ? "Key not saved — open Settings → Models to add it" : o.note}
            >
              <span>{o.label}</span>
              <span className="text-xs text-gray-500">{o.note}</span>
            </button>
          ))}
          {filtered.length === 0 && (
            <div className="px-2 py-1.5 text-xs text-gray-500">
              No model matches “{query}”.
            </div>
          )}
          {ollamaModels === null && (
            <div className="px-2 py-1.5 text-xs text-gray-500">
              Ollama is not running on this computer — start Ollama to use
              local models.
            </div>
          )}
          {ollamaModels !== null && ollamaModels.length === 0 && (
            <div className="px-2 py-1.5 text-xs text-gray-500">
              Ollama is running but no models are installed yet — pull one in
              Settings → Models.
            </div>
          )}
          {airllmInstalled && airllmModels.length === 0 && (
            <div className="px-2 py-1.5 text-xs text-gray-500">
              AirLLM is installed but no AirLLM models are downloaded yet —
              get the biggest model this PC can run in Settings → Models.
            </div>
          )}
          <button
            className="mt-1 w-full rounded-md px-2 py-1.5 text-left text-sm font-medium text-teal-700 hover:bg-teal-50 dark:text-teal-300"
            onClick={() => {
              setOpen(false);
              onConfigureProviders();
            }}
          >
            Configure providers →
          </button>
        </div>
      )}
    </div>
  );
}
