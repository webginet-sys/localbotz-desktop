import { useEffect, useState } from "react";
import { Page, Section } from "./common";
import { useSettings } from "../../lib/settings";

const ACTIONS = [
  { id: "newChat", label: "New session" },
  { id: "newBot", label: "New bot" },
  { id: "toggleSidebar", label: "Toggle sidebar" },
  { id: "openSettings", label: "Open settings" },
  { id: "stopRun", label: "Stop run" },
  { id: "closeTab", label: "Close tab" },
  { id: "nextTab", label: "Next tab" },
  { id: "previousTab", label: "Previous tab" },
  { id: "searchSessions", label: "Search sessions" },
];

function describeShortcut(value: string): string {
  return value || "Unbound";
}

export default function Keyboard() {
  const { settings, update } = useSettings();
  const [capturing, setCapturing] = useState<string | null>(null);
  const [local, setLocal] = useState<Record<string, string>>({});

  useEffect(() => {
    setLocal(settings.shortcuts);
  }, [settings.shortcuts]);

  useEffect(() => {
    if (!capturing) return;
    const handler = (e: KeyboardEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const parts: string[] = [];
      if (e.ctrlKey || e.metaKey) parts.push("Ctrl");
      if (e.altKey) parts.push("Alt");
      if (e.shiftKey) parts.push("Shift");
      const key = e.key.length === 1 ? e.key.toUpperCase() : e.key;
      if (["Control", "Alt", "Shift", "Meta"].includes(e.key)) return;
      parts.push(key);
      const combo = parts.join("+");
      const next = { ...local, [capturing]: combo };
      setLocal(next);
      update({ shortcuts: next });
      setCapturing(null);
    };
    window.addEventListener("keydown", handler, true);
    return () => window.removeEventListener("keydown", handler, true);
  }, [capturing, local, update]);

  const unbind = (id: string) => {
    const next = { ...local, [id]: "" };
    setLocal(next);
    update({ shortcuts: next });
  };

  return (
    <Page title="Keyboard shortcuts" sub="Click a shortcut, then press the keys.">
      <Section title="Shortcuts">
        {ACTIONS.map((a) => (
          <div key={a.id} className="flex items-center justify-between gap-3">
            <span className="text-sm font-medium">{a.label}</span>
            <span className="flex items-center gap-2">
              <code className="rounded bg-gray-100 px-2 py-1 font-mono text-xs dark:bg-slate-800">
                {describeShortcut(local[a.id] ?? "")}
              </code>
              <button
                className="btn-ghost !px-2 !py-1 text-xs"
                onClick={() => setCapturing(a.id)}
              >
                {capturing === a.id ? "Press keys…" : "Change"}
              </button>
              <button
                className="btn-ghost !px-2 !py-1 text-xs"
                onClick={() => unbind(a.id)}
              >
                Unbind
              </button>
            </span>
          </div>
        ))}
        <p className="text-sm text-gray-500">
          Next / Previous tab cycle through the tabs in the title bar and
          wrap around. Close tab never closes the last tab. Search sessions
          jumps to Sessions and focuses the session search. Unbound means
          the shortcut is off. There is no terminal in this app, so no
          terminal shortcuts are listed.
        </p>
      </Section>
    </Page>
  );
}
