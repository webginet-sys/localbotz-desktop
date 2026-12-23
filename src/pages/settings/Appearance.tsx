import { useRef, useState } from "react";
import { Page, Row, Section, Toggle } from "./common";
import { ACCENTS, THEMES, useSettings } from "../../lib/settings";

/**
 * VS Code theme import: maps a VS Code colour theme's workbench
 * colours onto our CSS variables (see index.css). Only keys with a
 * real equivalent are mapped; anything unmapped keeps the Default
 * palette. A theme must at least define editor.background and
 * editor.foreground, otherwise there is nothing readable to apply.
 */
const VSCODE_COLOR_MAP: Array<[string, string]> = [
  ["editor.background", "--bg"],
  ["editor.foreground", "--text"],
  ["sideBar.background", "--surface"],
  ["editorWidget.background", "--surface"],
  ["sideBar.foreground", "--muted"],
  ["editorGroup.border", "--border"],
  ["sideBar.border", "--border"],
  ["editorWidget.border", "--border"],
  ["list.hoverBackground", "--accent-soft"],
];

function normalizeHex(v: unknown): string | null {
  if (typeof v !== "string") return null;
  const m = /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(v.trim());
  if (!m) return null;
  const h = m[1];
  return h.length === 3
    ? `#${h[0]}${h[0]}${h[1]}${h[1]}${h[2]}${h[2]}`.toLowerCase()
    : `#${h}`.toLowerCase();
}

function customThemeName(raw: string): string {
  try {
    const parsed = JSON.parse(raw) as { name?: unknown };
    return typeof parsed.name === "string" && parsed.name ? parsed.name : "VS Code theme";
  } catch {
    return "VS Code theme";
  }
}

export default function Appearance() {
  const { settings, update } = useSettings();
  const fileRef = useRef<HTMLInputElement>(null);
  const [importError, setImportError] = useState("");
  const hasCustom = settings.vscodeTheme !== "";

  async function importVscodeTheme(file: File) {
    setImportError("");
    let json: unknown;
    try {
      json = JSON.parse(await file.text());
    } catch {
      setImportError("That file is not valid JSON.");
      return;
    }
    if (!json || typeof json !== "object") {
      setImportError("That file is not a VS Code theme.");
      return;
    }
    const theme = json as { name?: unknown; type?: unknown; colors?: unknown };
    if (!theme.colors || typeof theme.colors !== "object") {
      setImportError("No workbench colours found in that file (needs a \"colors\" object).");
      return;
    }
    const colors = theme.colors as Record<string, unknown>;
    const vars: Record<string, string> = {};
    for (const [vscodeKey, cssVar] of VSCODE_COLOR_MAP) {
      const hex = normalizeHex(colors[vscodeKey]);
      if (hex) vars[cssVar] = hex;
    }
    if (!vars["--bg"] || !vars["--text"]) {
      setImportError(
        "No usable colours: a VS Code theme needs editor.background and editor.foreground.",
      );
      return;
    }
    const patch: Parameters<typeof update>[0] = {
      appearanceTheme: "Custom",
      vscodeTheme: JSON.stringify({
        name:
          typeof theme.name === "string" && theme.name ? theme.name : file.name,
        vars,
      }),
    };
    if (theme.type === "dark") patch.theme = "dark";
    if (theme.type === "light") patch.theme = "light";
    await update(patch);
  }
  return (
    <Page title="Appearance" sub="Themes, colours, size and density. Applied immediately.">
      <Section title="Theme">
        <Row
          label="Light or dark"
          control={
            <select
              className="input !w-auto"
              value={settings.theme}
              onChange={(e) =>
                update({ theme: e.target.value as "light" | "dark" | "system" })
              }
            >
              <option value="light">Light</option>
              <option value="dark">Dark</option>
              <option value="system">System</option>
            </select>
          }
        />
        <div>
          <span className="label">Theme</span>
          <div className="flex flex-wrap gap-2">
            {THEMES.map((t) => (
              <button
                key={t}
                className={`rounded-full px-3 py-1 text-sm font-medium ${
                  settings.appearanceTheme === t
                    ? "bg-teal-700 text-white"
                    : "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300"
                }`}
                onClick={() => update({ appearanceTheme: t })}
              >
                {t}
              </button>
            ))}
            {hasCustom && (
              <button
                className={`rounded-full px-3 py-1 text-sm font-medium ${
                  settings.appearanceTheme === "Custom"
                    ? "bg-teal-700 text-white"
                    : "bg-gray-100 text-gray-600 dark:bg-slate-800 dark:text-gray-300"
                }`}
                onClick={() => update({ appearanceTheme: "Custom" })}
              >
                Custom: {customThemeName(settings.vscodeTheme)}
              </button>
            )}
          </div>
        </div>
        <div>
          <span className="label">VS Code theme</span>
          <div className="flex flex-wrap items-center gap-2">
            <input
              ref={fileRef}
              type="file"
              accept=".json,application/json"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void importVscodeTheme(file);
              }}
            />
            <button className="btn-ghost text-sm" onClick={() => fileRef.current?.click()}>
              Import VS Code theme…
            </button>
            {hasCustom && (
              <button
                className="btn-ghost text-sm"
                onClick={() => update({ appearanceTheme: "Default", vscodeTheme: "" })}
              >
                Clear custom theme
              </button>
            )}
          </div>
          <p className="mt-1 text-sm text-gray-500">
            Imports a VS Code colour theme file (.json). Its editor and sidebar
            colours become a Custom theme; anything it does not define keeps the
            Default palette, and its light/dark type sets Light or Dark.
          </p>
          {importError && <p className="mt-1 text-sm text-red-600">{importError}</p>}
        </div>
        <div>
          <span className="label">Accent colour</span>
          <div className="flex gap-2">
            {ACCENTS.map((a) => (
              <button
                key={a}
                aria-label={`Accent ${a}`}
                className={`h-8 w-8 rounded-full border-2 ${
                  settings.accent === a ? "border-gray-900 dark:border-white" : "border-transparent"
                }`}
                style={{ background: a }}
                onClick={() => update({ accent: a })}
              />
            ))}
          </div>
        </div>
      </Section>
      <Section title="Layout">
        <Row
          label="Contrast"
          control={
            <select
              className="input !w-auto"
              value={settings.contrast}
              onChange={(e) =>
                update({ contrast: e.target.value as "standard" | "high" })
              }
            >
              <option value="standard">Standard</option>
              <option value="high">High</option>
            </select>
          }
        />
        <Row
          label="Corners"
          control={
            <select
              className="input !w-auto"
              value={settings.corners}
              onChange={(e) =>
                update({ corners: e.target.value as "sharp" | "default" | "round" })
              }
            >
              <option value="sharp">Sharp</option>
              <option value="default">Default</option>
              <option value="round">Round</option>
            </select>
          }
        />
        <Row
          label="Density"
          control={
            <select
              className="input !w-auto"
              value={settings.density}
              onChange={(e) =>
                update({ density: e.target.value as "comfortable" | "compact" })
              }
            >
              <option value="comfortable">Comfortable</option>
              <option value="compact">Compact</option>
            </select>
          }
        />
        <Row
          label="Translucent panels"
          hint="Cards and the side rail go semi-transparent with a blur, inside the app. The window itself stays opaque."
          control={
            <Toggle
              checked={settings.translucent}
              onChange={(v) => update({ translucent: v })}
              label="Translucent panels"
            />
          }
        />
        <Row
          label="Rail icons only"
          hint="Hide the labels in the left rail."
          control={
            <Toggle
              checked={settings.railIconsOnly}
              onChange={(v) => update({ railIconsOnly: v })}
              label="Rail icons only"
            />
          }
        />
        <Row
          label="Two rows of tabs"
          hint="On: title-bar tabs wrap onto a second row. Off: one row that scrolls sideways."
          control={
            <Toggle
              checked={settings.twoRowsOfTabs}
              onChange={(v) => update({ twoRowsOfTabs: v })}
              label="Two rows of tabs"
            />
          }
        />
      </Section>
      <Section title="Text">
        <Row
          label="Text size"
          control={
            <select
              className="input !w-auto"
              value={settings.textSize}
              onChange={(e) => update({ textSize: Number(e.target.value) })}
            >
              <option value={13}>13</option>
              <option value={14}>14</option>
              <option value={15}>15</option>
            </select>
          }
        />
        <Row
          label="Interface font"
          control={
            <select
              className="input !w-auto"
              value={settings.interfaceFont}
              onChange={(e) => update({ interfaceFont: e.target.value })}
            >
              <option value="System">System</option>
              <option value="Segoe UI">Segoe UI</option>
              <option value="Inter">Inter</option>
            </select>
          }
        />
        <Row
          label="Code font"
          control={
            <select
              className="input !w-auto"
              value={settings.codeFont}
              onChange={(e) => update({ codeFont: e.target.value })}
            >
              <option value="System mono">System mono</option>
              <option value="Consolas">Consolas</option>
              <option value="Cascadia Code">Cascadia Code</option>
            </select>
          }
        />
        <Row
          label="Reduce motion"
          control={
            <Toggle
              checked={settings.reduceMotion}
              onChange={(v) => update({ reduceMotion: v })}
              label="Reduce motion"
            />
          }
        />
      </Section>
    </Page>
  );
}
