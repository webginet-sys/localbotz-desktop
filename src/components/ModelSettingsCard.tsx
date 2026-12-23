import { useEffect, useRef, useState } from "react";
import {
  sidecar,
  type EngineModel,
  type EngineModelSettings,
} from "../lib/sidecar";
import { Segmented } from "../pages/settings/common";

/** Per-model chat settings (Settings > Chat): model selector card,
 * standard settings — Thinking Off/High, system prompt, temperature
 * Precise-Creative, max output tokens, Advanced. Each model keeps
 * its own settings; per-request values override these defaults. */
export default function ModelSettingsCard({ readOnly = false }: { readOnly?: boolean }) {
  const [models, setModels] = useState<EngineModel[]>([]);
  const [modelId, setModelId] = useState("");
  const [form, setForm] = useState<EngineModelSettings | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const syncedFor = useRef("");

  useEffect(() => {
    sidecar
      .engineCatalog()
      .then((c) => setModels(c.models))
      .catch((e: Error) => setError(e.message));
  }, []);

  const model = models.find((m) => m.id === modelId) ?? models[0];

  useEffect(() => {
    if (model && syncedFor.current !== model.id) {
      syncedFor.current = model.id;
      setModelId(model.id);
      setForm({ ...model.settings });
      setError("");
    }
  }, [model]);

  const save = async (reset = false) => {
    if (!model || !form) return;
    setBusy(reset ? "reset" : "save");
    setError("");
    try {
      const result = reset
        ? await sidecar.engineResetSettings(model.id)
        : await sidecar.engineSaveSettings(model.id, form);
      setForm({ ...result.settings });
      setNotice(
        reset
          ? `${model.name} settings reset to recommended.`
          : `${model.name} settings saved — they apply from the next message${
              result.reload_required ? "; reload the model for context/GPU-layer changes" : ""
            }.`,
      );
      const c = await sidecar.engineCatalog();
      setModels(c.models);
      syncedFor.current = model.id;
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy("");
    }
  };

  if (!model || !form) {
    return (
      <div className="card">
        <p className="text-sm text-gray-500">
          {error || "Loading models…"}
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <div className="card">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-sm font-medium">Model</div>
            <div className="text-xs text-gray-500">
              Each model keeps its own settings. Every chat with it uses
              them from its next message.
            </div>
          </div>
          <select
            className="input !w-auto min-w-64"
            value={model.id}
            disabled={readOnly}
            onChange={(e) => {
              syncedFor.current = "";
              setModelId(e.target.value);
            }}
            aria-label="Model for settings"
          >
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name} ({m.quant}){m.loaded ? " · loaded" : m.installed ? " · installed" : ""}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="card">
        <h2 className="section-title">Standard settings</h2>
        <p className="-mt-2 mb-3 text-xs text-gray-500">
          The settings this model&apos;s makers recommend
          {model.settings_customized ? " — customized by you" : ""}.
        </p>

        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 py-3 dark:border-slate-800">
          <div>
            <div className="text-sm font-medium">Thinking</div>
            <div className="text-xs text-gray-500">
              {model.supports_thinking
                ? "Where new chats start; each chat can change it beside Send."
                : `${model.name} does not support a thinking mode.`}
            </div>
          </div>
          <Segmented
            label="Thinking mode"
            value={form.thinking}
            disabled={readOnly}
            onChange={(v) => setForm({ ...form, thinking: v })}
            options={[
              { value: "off", label: "Off" },
              { value: "high", label: "High", disabled: !model.supports_thinking },
            ]}
          />
        </div>

        <label className="block border-t border-gray-100 py-3 text-sm dark:border-slate-800">
          <span className="font-medium">System prompt</span>
          <textarea
            className="input mt-2 w-full"
            rows={3}
            value={form.system_prompt}
            disabled={readOnly}
            onChange={(e) => setForm({ ...form, system_prompt: e.target.value })}
          />
        </label>

        <div className="border-t border-gray-100 py-3 dark:border-slate-800">
          <div className="flex justify-between text-sm">
            <span className="font-medium">Temperature</span>
            <span>{form.temperature}</span>
          </div>
          <input
            type="range"
            min={0}
            max={2}
            step={0.05}
            value={form.temperature}
            disabled={readOnly}
            onChange={(e) => setForm({ ...form, temperature: Number(e.target.value) })}
            className="mt-2 w-full"
            aria-label="Temperature"
          />
          <div className="flex justify-between text-xs text-gray-500">
            <span>Precise</span>
            <span>Creative</span>
          </div>
        </div>

        <label className="block border-t border-gray-100 py-3 text-sm dark:border-slate-800">
          <span className="font-medium">Max output tokens</span>
          <input
            type="number"
            className="input mt-2 w-full"
            min={1}
            max={32768}
            value={form.max_output_tokens}
            disabled={readOnly}
            onChange={(e) => setForm({ ...form, max_output_tokens: Number(e.target.value) })}
          />
        </label>

        <details className="border-t border-gray-100 py-3 dark:border-slate-800">
          <summary className="cursor-pointer text-sm font-medium">Advanced</summary>
          <div className="mt-3 grid grid-cols-2 gap-3">
            <label className="text-sm">
              Top P (0.01–1)
              <input type="number" step={0.01} min={0.01} max={1} className="input mt-1 w-full"
                value={form.top_p} disabled={readOnly}
                onChange={(e) => setForm({ ...form, top_p: Number(e.target.value) })} />
            </label>
            <label className="text-sm">
              Context length
              <input type="number" step={512} min={512} max={131072} className="input mt-1 w-full"
                value={form.context_length} disabled={readOnly}
                onChange={(e) => setForm({ ...form, context_length: Number(e.target.value) })} />
            </label>
            <label className="text-sm">
              GPU layers
              <select className="input mt-1 w-full" disabled={readOnly}
                value={form.gpu_layers === null ? "auto" : form.gpu_layers === -1 ? "all" : "custom"}
                onChange={(e) => setForm({ ...form,
                  gpu_layers: e.target.value === "auto" ? null : e.target.value === "all" ? -1 : 20 })}
                aria-label="GPU layers mode">
                <option value="auto">Auto (recommended)</option>
                <option value="all">All layers on GPU</option>
                <option value="custom">Custom number…</option>
              </select>
              {form.gpu_layers !== null && form.gpu_layers >= 0 && (
                <input type="number" min={0} max={999} className="input mt-1 w-full"
                  value={form.gpu_layers} disabled={readOnly}
                  onChange={(e) => setForm({ ...form, gpu_layers: Number(e.target.value) })}
                  aria-label="GPU layers count" />
              )}
            </label>
            <label className="text-sm">
              Seed (empty = random)
              <input type="number" min={0} max={2147483647} className="input mt-1 w-full"
                value={form.seed ?? ""} disabled={readOnly}
                onChange={(e) => setForm({ ...form,
                  seed: e.target.value === "" ? null : Number(e.target.value) })} />
            </label>
          </div>
          <p className="mt-2 text-xs text-gray-500">
            Context/GPU-layer changes apply next time the model loads.
            Per-request values from Hub/apps override these defaults.
          </p>
        </details>

        {error && <p className="mt-2 text-sm text-red-700">{error}</p>}
        {notice && <p className="mt-2 text-sm text-teal-700 dark:text-teal-300">{notice}</p>}
        <div className="mt-3 flex flex-wrap gap-2">
          <button className="btn-primary !py-1 text-sm" disabled={readOnly || busy !== ""}
            onClick={() => void save(false)}>
            {busy === "save" ? "Saving…" : "Save settings"}
          </button>
          <button className="btn-ghost !py-1 text-sm" disabled={readOnly || busy !== ""}
            onClick={() => void save(true)}>
            {busy === "reset" ? "Resetting…" : "Reset to recommended"}
          </button>
        </div>
      </div>
    </div>
  );
}
