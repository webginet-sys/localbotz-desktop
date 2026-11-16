import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { sidecar } from "../lib/sidecar";
import type { Bot } from "../lib/sidecar";
import type { LicenseState } from "../lib/types";

export interface BotTemplate {
  id: string;
  name: string;
  category: string;
  description: string;
  instructions: string;
  persona: string;
  avatar?: { shape?: string; colour?: string; accessory?: string } | string | null;
  model?: string | null;
}

const SHAPES = ["robot", "circle", "square", "spark"];
const COLOURS = ["teal", "blue", "green", "amber", "rose", "slate"];
const ACCESSORIES = ["none", "glasses", "hat", "headphones", "bow"];
const CATEGORIES = ["Featured", "Personal Assistant", "Productivity", "Research", "More"];

const COLOUR_HEX: Record<string, string> = {
  teal: "#0f766e",
  blue: "#2563eb",
  green: "#16a34a",
  amber: "#d97706",
  rose: "#e11d48",
  slate: "#475569",
};

const ACCESSORY_MARK: Record<string, string> = {
  none: "",
  glasses: "👓",
  hat: "🎩",
  headphones: "🎧",
  bow: "🎀",
};

const CHECK_IN_LABEL: Record<string, string> = {
  off: "Off",
  hourly: "Hourly",
  daily: "Daily",
  weekdays: "Weekdays",
  weekly: "Weekly",
};

const CHECK_INS = ["off", "hourly", "daily", "weekdays", "weekly"];

function modelLabel(model: string): string {
  if (model === "app-default") return "App default";
  if (model === "auto") return "Auto";
  return model;
}

/** A bot's avatar: a small coloured shape with a tiny accessory mark. */
function Avatar({
  shape,
  colour,
  accessory,
  size = 36,
}: {
  shape: string;
  colour: string;
  accessory: string;
  size?: number;
}) {
  return (
    <span
      className="relative inline-flex shrink-0 items-center justify-center"
      style={{ width: size, height: size }}
    >
      <span
        style={{
          width: size,
          height: size,
          background: COLOUR_HEX[colour] ?? COLOUR_HEX.slate,
          borderRadius:
            shape === "circle" ? "50%" : shape === "square" ? "4px" : "10px",
          transform: shape === "spark" ? "rotate(45deg) scale(0.75)" : undefined,
        }}
      />
      {accessory !== "none" && ACCESSORY_MARK[accessory] && (
        <span className="absolute -right-1 -top-1 text-sm leading-none">
          {ACCESSORY_MARK[accessory]}
        </span>
      )}
    </span>
  );
}

function OptionButtons({
  values,
  value,
  onPick,
  disabled,
  renderLabel,
}: {
  values: string[];
  value: string;
  onPick: (v: string) => void;
  disabled: boolean;
  renderLabel: (v: string) => ReactNode;
}) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {values.map((v) => (
        <button
          key={v}
          type="button"
          disabled={disabled}
          onClick={() => onPick(v)}
          className={`rounded-md border px-2 py-1 text-sm capitalize ${
            value === v
              ? "border-teal-600 bg-teal-50 font-medium dark:bg-teal-950"
              : "border-gray-200 hover:border-gray-400 dark:border-slate-700"
          }`}
        >
          {renderLabel(v)}
        </button>
      ))}
    </div>
  );
}

export default function Bots({
  license,
  readOnly,
  onOpenSession,
}: {
  license: LicenseState;
  readOnly: boolean;
  onOpenSession: (sessionId: string) => void;
}) {
  const [tab, setTab] = useState("Featured");
  const [bots, setBots] = useState<Bot[]>([]);
  const [botsLoaded, setBotsLoaded] = useState(false);
  const [listError, setListError] = useState("");
  const nameInputRef = useRef<HTMLInputElement | null>(null);
  const [templates, setTemplates] = useState<BotTemplate[]>([]);
  const [templatesSource, setTemplatesSource] = useState<"vps" | "built-in" | null>(null);
  const [templatesNote, setTemplatesNote] = useState("");
  const [templatesLoading, setTemplatesLoading] = useState(true);
  const [templatesError, setTemplatesError] = useState("");
  const [modelOptions, setModelOptions] = useState<{ value: string; label: string }[]>([
    { value: "app-default", label: "App default" },
    { value: "auto", label: "Auto — router picks" },
  ]);

  // Make-a-bot form. editingId set while editing an existing bot.
  const [editingId, setEditingId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [persona, setPersona] = useState("");
  const [instructions, setInstructions] = useState("");
  const [description, setDescription] = useState("");
  const [shape, setShape] = useState("robot");
  const [colour, setColour] = useState("teal");
  const [accessory, setAccessory] = useState("none");
  const [checkIn, setCheckIn] = useState("off");
  const [model, setModel] = useState("app-default");
  const [formError, setFormError] = useState("");
  const [saving, setSaving] = useState(false);

  const limits = license.claims?.limits;
  // null = unlimited bots on the plan; no claims yet falls back to 2.
  const maxBots = limits ? limits.bots : 2;
  const botsUsed = bots.length;
  const atLimit = maxBots !== null && botsUsed >= maxBots;
  // At the limit you cannot make a new bot, but you can still edit one.
  const formDisabled = readOnly || (atLimit && !editingId);

  const refreshBots = useCallback(async () => {
    try {
      const data = await sidecar.listBots();
      setBots(data.bots ?? []);
      setListError("");
    } catch (e) {
      setListError((e as Error).message);
    } finally {
      setBotsLoaded(true);
    }
  }, []);

  useEffect(() => {
    void refreshBots();
    let cancelled = false;
    sidecar
      .botTemplates()
      .then((data) => {
        if (cancelled) return;
        setTemplates(data.templates ?? []);
        setTemplatesSource(data.source === "vps" ? "vps" : "built-in");
        setTemplatesNote(data.note ?? "");
        setTemplatesLoading(false);
      })
      .catch((e) => {
        if (!cancelled) {
          setTemplatesError((e as Error).message);
          setTemplatesLoading(false);
        }
      });
    // Same model sources as Sessions' ModelPicker: Ollama models on
    // this computer, then AirLLM models on disk.
    sidecar
      .ollamaModels()
      .then((data) => {
        if (cancelled || !data.running) return;
        const opts = data.models.map((m) => ({
          value: `ollama:${m.name}`,
          label: `Ollama · ${m.name}`,
        }));
        setModelOptions((prev) => [...prev, ...opts]);
      })
      .catch(() => {
        /* Ollama down — App default and Auto still work */
      });
    sidecar
      .airllmModels()
      .then((data) => {
        if (cancelled) return;
        const opts = data.models.map((m) => ({
          value: `airllm:${m.repo_id}`,
          label: `AirLLM · ${m.repo_id}`,
        }));
        setModelOptions((prev) => [...prev, ...opts]);
      })
      .catch(() => {
        /* AirLLM not installed — nothing to list */
      });
    return () => {
      cancelled = true;
    };
  }, [refreshBots]);

  // A bot saved with a model that is no longer installed still shows
  // its model in the select instead of blanking it.
  const modelSelectOptions = modelOptions.some((o) => o.value === model)
    ? modelOptions
    : model
      ? [...modelOptions, { value: model, label: model }]
      : modelOptions;

  const clearForm = () => {
    setEditingId(null);
    setName("");
    setPersona("");
    setInstructions("");
    setDescription("");
    setShape("robot");
    setColour("teal");
    setAccessory("none");
    setCheckIn("off");
    setModel("app-default");
    setFormError("");
  };

  const applyTemplate = (t: BotTemplate) => {
    setEditingId(null);
    setName(t.name);
    setPersona(t.persona ?? "");
    setInstructions(t.instructions ?? "");
    setDescription(t.description ?? "");
    const av = t.avatar;
    if (av && typeof av === "object") {
      if (av.shape && SHAPES.includes(av.shape)) setShape(av.shape);
      if (av.colour && COLOURS.includes(av.colour)) setColour(av.colour);
      if (av.accessory && ACCESSORIES.includes(av.accessory))
        setAccessory(av.accessory);
    }
    if (t.model) setModel(t.model);
    setFormError("");
  };

  const startEdit = (b: Bot) => {
    setEditingId(b.id);
    setName(b.name);
    setPersona(b.persona ?? "");
    setInstructions(b.instructions ?? "");
    setDescription(b.description ?? "");
    if (SHAPES.includes(b.avatar_shape)) setShape(b.avatar_shape);
    if (COLOURS.includes(b.avatar_colour)) setColour(b.avatar_colour);
    if (ACCESSORIES.includes(b.avatar_accessory))
      setAccessory(b.avatar_accessory);
    setCheckIn(b.check_in || "off");
    setModel(b.model || "app-default");
    setFormError("");
  };

  const save = async () => {
    if (!name.trim() || saving) return;
    setSaving(true);
    setFormError("");
    const payload = {
      name: name.trim(),
      persona,
      instructions,
      avatar_shape: shape,
      avatar_colour: colour,
      avatar_accessory: accessory,
      description,
      check_in: checkIn,
      model,
    };
    try {
      if (editingId) await sidecar.updateBot(editingId, payload);
      else await sidecar.createBot(payload);
      clearForm();
      await refreshBots();
    } catch (e) {
      // A 403 from the plan limit arrives here as its plain message.
      setFormError((e as Error).message);
    } finally {
      setSaving(false);
    }
  };

  const remove = async (b: Bot) => {
    if (!window.confirm(`Delete the bot "${b.name}"?`)) return;
    try {
      await sidecar.deleteBot(b.id);
      if (editingId === b.id) clearForm();
      await refreshBots();
    } catch (e) {
      setListError((e as Error).message);
    }
  };

  const open = async (b: Bot) => {
    try {
      const { session_id } = await sidecar.getBotSession(b.id);
      onOpenSession(session_id);
    } catch (e) {
      setListError(`Could not open ${b.name}: ${(e as Error).message}`);
    }
  };

  const visible =
    tab === "Featured"
      ? templates.slice(0, 6)
      : tab === "More"
        ? templates
        : templates.filter((t) => t.category === tab);

  return (
    <div className="mx-auto max-w-4xl px-6 py-8">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h1 className="page-title">Bots</h1>
          <p className="page-sub">
            A bot is a standing agent with its own instructions, schedule,
            memory and chats.
          </p>
        </div>
        <span className="pill">
          {botsUsed} of {maxBots === null ? "∞" : maxBots} bots on the{" "}
          {license.claims?.plan ?? "free"} plan
        </span>
      </div>

      {atLimit && (
        <div className="mt-4 rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-800">
          You have used all {maxBots} bot slots on your plan. Upgrade to make
          more.
        </div>
      )}

      <div className="card mt-6">
        <h2 className="section-title">
          {editingId ? "Edit bot" : "Make a bot"}
        </h2>
        <div className="grid gap-3 md:grid-cols-2">
          <div>
            <label className="label" htmlFor="bot-name">Name your bot</label>
            <input id="bot-name" ref={nameInputRef} className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Chief of Staff" disabled={formDisabled} />
          </div>
          <div>
            <label className="label" htmlFor="bot-persona">Persona</label>
            <input id="bot-persona" className="input" value={persona} onChange={(e) => setPersona(e.target.value)} placeholder="Reliable, detail-oriented, quiet" disabled={formDisabled} />
          </div>
          <div className="md:col-span-2">
            <label className="label" htmlFor="bot-instructions">Instructions</label>
            <textarea id="bot-instructions" className="input min-h-20" value={instructions} onChange={(e) => setInstructions(e.target.value)} placeholder="Which tools to use, what to do, what to ignore…" disabled={formDisabled} />
          </div>
          <div className="md:col-span-2">
            <label className="label" htmlFor="bot-desc">Description</label>
            <input id="bot-desc" className="input" value={description} onChange={(e) => setDescription(e.target.value)} placeholder="One line shown in the Bots list" disabled={formDisabled} />
          </div>
          <div className="md:col-span-2">
            <span className="label">Avatar</span>
            <div className="flex flex-wrap items-center gap-4">
              <Avatar shape={shape} colour={colour} accessory={accessory} size={40} />
              <div className="space-y-2">
                <OptionButtons values={SHAPES} value={shape} onPick={setShape} disabled={formDisabled} renderLabel={(v) => v} />
                <OptionButtons values={COLOURS} value={colour} onPick={setColour} disabled={formDisabled} renderLabel={(v) => (
                  <span className="flex items-center gap-1.5">
                    <span className="inline-block h-3 w-3 rounded-full" style={{ background: COLOUR_HEX[v] }} />
                    {v}
                  </span>
                )} />
                <OptionButtons values={ACCESSORIES} value={accessory} onPick={setAccessory} disabled={formDisabled} renderLabel={(v) => (v === "none" ? "None" : `${ACCESSORY_MARK[v]} ${v}`)} />
              </div>
            </div>
          </div>
          <div>
            <label className="label" htmlFor="bot-schedule">Checks in</label>
            <select id="bot-schedule" className="input" value={checkIn} onChange={(e) => setCheckIn(e.target.value)} disabled={formDisabled}>
              {CHECK_INS.map((c) => (
                <option key={c} value={c}>{CHECK_IN_LABEL[c]}</option>
              ))}
            </select>
          </div>
          <div>
            <label className="label" htmlFor="bot-model">Model</label>
            <select id="bot-model" className="input" value={model} onChange={(e) => setModel(e.target.value)} disabled={formDisabled}>
              {modelSelectOptions.map((o) => (
                <option key={o.value} value={o.value}>{o.label}</option>
              ))}
            </select>
          </div>
        </div>
        {formError && (
          <p className="mt-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
            {formError}
          </p>
        )}
        <div className="mt-4 flex gap-2">
          <button className="btn-primary" onClick={() => void save()} disabled={formDisabled || saving || !name.trim()}>
            {saving ? "Saving…" : editingId ? "Save changes" : "Create bot"}
          </button>
          {editingId && (
            <button className="btn-ghost" onClick={clearForm} disabled={saving}>
              Cancel edit
            </button>
          )}
        </div>
      </div>

      <h2 className="section-title mt-8">Templates</h2>
      <p className="mb-3 text-sm text-gray-500">
        {templatesLoading
          ? "Loading templates…"
          : templatesError
            ? `Could not load templates: ${templatesError}`
            : templatesSource === "vps"
              ? "Templates from your VPS"
              : `Built-in templates — ${templatesNote}`}
      </p>
      <div className="mb-3 flex gap-2">
        {CATEGORIES.map((c) => (
          <button
            key={c}
            className={`rounded-full px-3 py-1 text-sm font-medium ${
              tab === c ? "bg-teal-700 text-white" : "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300"
            }`}
            onClick={() => setTab(c)}
          >
            {c}
          </button>
        ))}
      </div>
      {!templatesLoading && !templatesError && visible.length === 0 && (
        <p className="text-sm text-gray-500">No templates in this category.</p>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {visible.map((t) => (
          <button
            key={t.id}
            className="card text-left hover:border-teal-600"
            onClick={() => applyTemplate(t)}
            disabled={formDisabled}
          >
            <div className="flex items-center justify-between">
              <span className="font-medium">{t.name}</span>
              <span className="pill">{t.category}</span>
            </div>
            <p className="mt-1 text-sm text-gray-500">{t.description}</p>
          </button>
        ))}
      </div>

      <div className="mt-8">
        <h2 className="section-title">Your bots</h2>
        {listError && (
          <p className="mb-3 rounded-md bg-red-50 px-3 py-2 text-sm text-red-800">
            {listError}
          </p>
        )}
        {!botsLoaded ? (
          <p className="text-sm text-gray-500">Loading your bots…</p>
        ) : bots.length === 0 ? (
          <div className="card">
            <p className="font-medium">No bots yet</p>
            <p className="mt-1 text-sm text-gray-500">
              Make your first bot above — give it a name and instructions, or
              start from a template.
            </p>
            <button
              className="btn-primary mt-3"
              onClick={() => nameInputRef.current?.focus()}
              disabled={formDisabled}
            >
              Create your first bot
            </button>
          </div>
        ) : (
          <ul className="space-y-3">
            {bots.map((b) => (
              <li key={b.id} className="card flex items-center gap-3">
                <Avatar shape={b.avatar_shape} colour={b.avatar_colour} accessory={b.avatar_accessory} />
                <div className="min-w-0 flex-1">
                  <div className="font-medium">{b.name}</div>
                  {b.description && (
                    <p className="truncate text-sm text-gray-500">{b.description}</p>
                  )}
                  <p className="text-xs text-gray-500">
                    Checks in: {CHECK_IN_LABEL[b.check_in] ?? b.check_in} · Model:{" "}
                    {modelLabel(b.model)}
                    {b.next_check_in_at ? (
                      ` · Next check-in: ${new Date(b.next_check_in_at * 1000).toLocaleString()}`
                    ) : (
                      ""
                    )}
                  </p>
                </div>
                <div className="flex shrink-0 gap-1">
                  <button className="btn-ghost !py-1.5 text-sm" onClick={() => void open(b)} disabled={readOnly}>
                    Open
                  </button>
                  <button className="btn-ghost !py-1.5 text-sm" onClick={() => startEdit(b)} disabled={readOnly}>
                    Edit
                  </button>
                  <button className="btn-ghost !py-1.5 text-sm hover:text-red-600" onClick={() => void remove(b)} disabled={readOnly}>
                    Delete
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
