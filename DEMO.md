# LocalBotz + Creator Hub — 5-minute demo

For David / office / first customers. Honest demo: everything shown
is real except where labeled mock (engine backend until llama.cpp
is bundled for Windows — see MERGE_NOTES.md).

## 0. Start (30s)
- Desktop app: launch LocalBotz (hub + engine start automatically).
- Dev: `npm run hub` + `npm run sidecar` + `npm run dev`
  (merged env + tokens as in MERGE_NOTES.md).

## 1. Activate (30s)
Sign in → browser → `localbotz://activate` deep link → plan shows
in the rail. The Hub page plan/seats update automatically — one
license, no second hub key.

## 2. Your machine → free local model (90s)
Hub page → **Your machine**: GPU/RAM/disk, which models run well on
this PC. On the OMEN: 8B-class runs well, 12B offloads.
- Click **Download** on a model (progress shown, resumable), then
  **Load**, then **Use for Hub Cheap**.
- **Model settings:** pick the model, set Thinking (Off/High),
  system prompt, Temperature (Precise↔Creative), max output tokens
  (Advanced: top_p/context/GPU layers/seed), **Save** — each model
  remembers its own; **Reset to recommended** restores defaults.
- Or add **Magnitude** (free local) / paste a free **Gemini AI Studio**
  key in the full dashboard (Pro) and route `hub-cheap` to it.

## 3. Chat via hub-cheap (60s)
Sessions → model picker → **Hub Cheap** → ask a coding/office
question. Reply streams through the Hub; usage + cost appear on the
Hub page (local = $0).

## 4. Failover (60s)
Dashboard → Load Balancer: give `hub-cheap` two routes (e.g.
LocalBotz Engine first, Gemini second). Disable the first provider,
chat again — Hub fails over automatically; the failover counter
moves. This is the "one API, never stuck on a limit" story.

## 5. Employee key (Team) + budgets (60s)
Dashboard → Employees & Agents → create a key for an employee/agent
(role + monthly budget + allowed aliases). They use that key against
`http://127.0.0.1:18722/v1` (OpenAI-compatible) or via MCP
(`hub/mcp-server.js`). Real provider keys never leave this PC.

## 6. Usage & cost (30s)
Hub page → **Usage**: token-activity heatmap, streak, Today/All
time, model filter, input/cached/output tokens, requests,
generation speed, time to first token. Local models show $0.

## 7. Models + Connections (60s)
**Models** rail page: Your models (Load/Unload, fit bar, Est./
measured tok/s) and Explore — LocalBotz Picks ranked for this PC,
Hugging Face search/paste-a-link with fit verdicts and Best quant.
**Connections**: Pi/OpenCode/Codex/Claude Code etc. detected;
Connect shows what will change, creates an agent key, writes the
config with a backup (Team plan for agent keys).
Settings → **About**: versions, GitHub update check (Latest/Beta),
data folder.

## Close
One app: bots + office + routines, every AI provider behind one
local API, our own engine for free local models, employee keys with
budgets, Free/Pro/Team licensing. Next: Windows installer + signing,
llama.cpp bundle, Video Kit.
