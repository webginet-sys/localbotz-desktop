import { useState } from "react";
import { Page, Section } from "./common";
import { useSettings } from "../../lib/settings";

export default function Memory() {
  const { settings, update } = useSettings();
  const [draft, setDraft] = useState("");
  return (
    <Page
      title="Memory"
      sub="What the agent chose to remember across sessions, plus instructions that apply to every session."
    >
      <Section title="Remembered">
        {settings.memory.length === 0 ? (
          <p className="text-sm text-gray-500">
            Nothing remembered yet. Agents remember facts you ask them to keep.
          </p>
        ) : (
          <ul className="space-y-2">
            {settings.memory.map((m, i) => (
              <li key={i} className="flex items-center justify-between gap-3 rounded-md border border-gray-200 px-3 py-2 text-sm dark:border-slate-700">
                <span>{m}</span>
                <button
                  className="text-sm text-red-600"
                  onClick={() =>
                    update({ memory: settings.memory.filter((_, j) => j !== i) })
                  }
                >
                  Forget
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="flex gap-2">
          <input
            className="input"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="Remember something…"
            onKeyDown={(e) => {
              if (e.key === "Enter" && draft.trim()) {
                update({ memory: [...settings.memory, draft.trim()] });
                setDraft("");
              }
            }}
          />
          <button
            className="btn-primary"
            disabled={!draft.trim()}
            onClick={() => {
              update({ memory: [...settings.memory, draft.trim()] });
              setDraft("");
            }}
          >
            Add
          </button>
        </div>
      </Section>
      <Section title="Instructions for every session">
        <textarea
          className="input min-h-28"
          value={settings.globalInstructions}
          onChange={(e) => update({ globalInstructions: e.target.value })}
          placeholder="Instructions that apply to every session, e.g. 'Always answer in plain words.'"
        />
      </Section>
    </Page>
  );
}
