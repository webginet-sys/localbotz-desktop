# Architecture notes — LocalBotz Desktop

Maintained by the Webginet Team at Webginet Enterprise Private
Limited. This document describes how the desktop application, the
Creator Hub routing service and the LocalBotz Engine fit together.

LocalBotz is one product with three components. The **desktop app**
is the customer-facing application. **Creator Hub** is the provider
routing service inside it (providers, load balancing, failover,
employee keys, budgets, usage/cost, MCP, jobs). **LocalBotz Engine**
provides built-in local inference (open GGUF models via llama.cpp),
so no external runtime is required; Magnitude, Ollama and LM Studio
remain optional external providers. Licensing runs through the
LocalBotz account service with Free/Pro/Team plans. Cloud access
uses official provider APIs with the customer's own keys.

## Components

### Creator Hub sidecar (`hub/`)
- Source layout: `server.js`, `src/`, `public/` dashboard,
  `mcp-server.js` and `test/` in the `hub/` directory.
- Tauri shell (`src-tauri/src/main.rs`) spawns it next to the Python
  sidecar: fixed port **18722** (`LOCALBOTZ_HUB_PORT`), random
  per-launch local token, data under app-data `hub/`
  (`CREATOR_HUB_DATA_DIR`), killed on exit. Frontend gets URL/token
  via `get_hub_info`; Python sidecar via `LOCALBOTZ_HUB_URL/TOKEN`.
- Dev: `npm run hub` (set `CREATOR_HUB_MERGED=1`,
  `CREATOR_HUB_LOCAL_TOKEN=<same as VITE_HUB_TOKEN/LOCALBOTZ_HUB_TOKEN>`).

### Merged licensing (no double-gating)
- Hub merged mode (`CREATOR_HUB_MERGED=1`): standalone hub
  trial/license does **not** gate the API. The LocalBotz plan is
  pushed by the frontend (`POST /api/admin/plan`, local-token auth)
  after license load/heartbeat and persisted in the hub.
- Plan → hub limits (enforced in `hub/server.js`, mirrored in
  `src/lib/hub.ts`): **Free** 2 hub keys, local providers only
  (LocalBotz Engine/Ollama/Magnitude); **Pro** 10 keys, + cloud
  providers + MCP; **Team** 50 keys, + employee/agent keys +
  Video Kit flag.
- Standalone Creator Hub behavior is unchanged when merged mode is off.

### Hub page + Settings
- New **Hub** rail page: plan/seats, providers, alias routes
  (hub-cheap/fast/quality with failover chains), requests/failovers,
  estimated cost, provider test, Add Magnitude, open full dashboard.
  Loading/error/empty states included.
- Settings → Models: Creator Hub section (aliases, Magnitude entry,
  dashboard link); legacy keychain keys are kept for reference; chat keys are managed
  in the Hub.

### Sessions cloud/hub routing
- Model picker offers **Hub Cheap/Fast/Quality** (`hub:<alias>`);
  legacy `cloud:<provider>` picks route to `hub-quality`.
- Python agent (`sidecar/agent.py` + `sidecar/hub_client.py`) streams
  through hub `POST /v1/chat/completions` with OpenAI-style tool
  calling (+ fenced-JSON fallback). The app hub key is created once
  via local-token admin and stored in the existing secret store
  (OS keychain / 0600 file). Ollama/AirLLM paths unchanged.

### Your machine + LocalBotz Engine
- `sidecar/machine.py`: best-effort hardware detection (nvidia-smi,
  Windows WMI/PowerShell, macOS system_profiler, Linux /proc+lspci;
  unknown = unknown), free disk, live Magnitude/Ollama/LM Studio
  status, and a model-fit advisor (Runs well / RAM offload / Too big;
  Q4 size + context estimates labeled). Example — GTX 1070 Max-Q (7.9 GB VRAM) with 32 GB RAM: 4B–8B
  models run well, 12B–14B models offload to system RAM, 70B-class
  models are rated too big.
- `sidecar/engine.py`: model catalog with quant/license/attribution
  ("LocalBotz Engine · Gemma 4 12B"), user-clicked resumable GGUF
  download (+ SHA-256 when configured; license-gated models are
  never bypassed — import path instead), load/unload, idle-unload,
  RAM cap, GPU-layers auto from fit rating, status with
  weights/context estimates.
- Engine serves OpenAI-compatible `/engine/v1/*` on the Python
  sidecar and auto-registers in the Hub as provider
  **localbotz-engine** ($0, Free plan), token refreshed each launch,
  so `hub-cheap` can route to our own engine first.
- Inference backends: llama-cpp-python when available, otherwise a
  bundled llama-server. `LOCALBOTZ_ENGINE_MOCK=1` selects a mock
  backend used by the test suite; the UI labels it as such.
- **Per-model settings:** each catalog model keeps its
  own settings in `engine/model-settings.json` — thinking off/high
  (disabled with a note where the model doesn't support it), system
  prompt, temperature 0–2 (Precise↔Creative), max output tokens, and
  Advanced top_p / context length / GPU layers (auto/all/custom) /
  seed. UI in Your machine → Model settings with save +
  reset-to-recommended. Context/GPU layers apply on load (UI flags
  reload); the rest are chat defaults that per-request
  OpenAI-compatible params override — Hub passes those through
  unchanged. Routes: `GET/POST /engine/settings`,
  `POST /engine/settings/reset`.

### Usage analytics
- Hub usage rows now record input/output/**cached** tokens (OpenAI
  `prompt_tokens_details`, Anthropic `cache_read_input_tokens`),
  **TTFT** (first streamed content token), total duration, model/
  provider/alias, failover, cost; providers that report no usage get
  a labeled estimate (`usageEstimated`). Engine chats return split
  estimated usage; direct (non-hub) engine calls record into the
  sidecar usage log via the `X-Creator-Hub` marker (no doubles).
- `GET /api/admin/usage/analytics?range=today|all&model=` (pure
  aggregation in `hub/src/usageStats.js`): totals, generation speed
  (output tok/s, TTFT-excluded when streaming), avg TTFT, 365-day
  daily series, streak, model list.
- UI: **Usage** section on Hub page + Settings → Usage — model
  filter, Today/All time, token-activity heatmap (months, Mon/Wed/Fri
  rows, Less–More, per-day tooltip), streak + past-year tokens,
  Input/Cached/Output, Requests, Generation speed, Time to first
  token, loading/empty/error states.

### About / Updates
- Settings → About: app + Creator Hub + Engine versions, data/config
  folder path with Open-folder (fixed path only), links
  (localbotz.io, both GitHub repos, releases), licences incl. open
  models + llama.cpp attribution.
- Update check queries **GitHub Releases**
  (`webginet-sys/localbotz-desktop`) via sidecar
  `GET /updates/github?channel=latest|beta`: states
  checking/up-to-date/update-available/no-releases/error+retry;
  an offline check reports an error state rather than "up to date";
  nothing downloads
  or installs automatically. Auto-check toggle + Latest/Beta channel
  persisted in settings. The existing signed VPS manifest check
  (`/vps/updates`) is unchanged.

### Models page
- New **Models** rail page. **Your models (n)**: downloaded models
  with quant/context/size, Est. tok/s (measured Usage speed replaces
  it once run), fit bar, Load/Unload, overflow menu (settings, set
  as hub-cheap, show folder, source page, delete), machine summary
  line, search/sort/filter, model folders (add folder → import
  GGUFs, originals untouched).
- **Explore**: search box (HF search or paste a link → resolves
  repo/quants), Supported families (llama.cpp reality, with note),
  **LocalBotz Picks** ranked 1/2/3 for this machine (fit bar,
  downloaded ✓; no speculative-decoding badge — engine doesn't
  support it yet, so none is claimed), Popular on Hugging Face with
  Popular/Uncensored/Finetunes tabs, downloads, author, quant count,
  size, fit verdict, expandable quant rows with **Best quant**
  highlighted (largest fully-on-GPU, else smallest offload).
- Backend `sidecar/hf_models.py` (HF API, mockable) + engine custom
  model registry/folders/delete persisted in
  `engine/custom-models.json`. Download only on user click; gated
  models show license/import path, never bypassed.

### Connections page
- New **Connections** rail page: detects Pi, OpenCode, Hermes,
  OpenClaw, Codex, Claude Code, Oh My Pi, Cline (+ generic
  OpenAI-compatible/MCP) via PATH/config dirs; Installed /
  Not installed sections, Connected/Not connected status, official
  Install links.
- Connect: preview of exact changes → dedicated agent hub key
  (role coder, monthly budget, alias hub-quality/fast/cheap) created
  via Hub admin API → sidecar writes the tool config (provider
  and/or MCP entry per tool) with timestamped backup. Disconnect
  removes only `localbotz-hub` entries. Tools' own logins are never
  touched. Note: agent keys are Team-plan in merged licensing; the
  UI says so plainly when the hub refuses.

## Testing

- Hub: `npm run test:hub` — routing, failover, licensing, usage
  analytics and endpoint checks.
- Frontend: `npm run build` (TypeScript + Vite production build).
- Python sidecar: `npm run test:sidecar` — machine/engine, hub
  integration, update checks, model catalog and Connections config
  handling, plus the broader sidecar suite.
- The Rust shell is compiled in CI; the Windows workflow
  (`.github/workflows/build-windows.yml`) builds the installer on
  every push to `main` and `creator-hub-merge`. Run `cargo check`
  locally when changing `src-tauri/`.

## Roadmap

1. **llama.cpp bundling (Windows):** ship prebuilt llama-server
   builds (CPU, Vulkan and CUDA variants) in the installer, select
   the variant from detected hardware, and include the llama.cpp
   and model license texts.
2. **Code signing:** sign release installers (see
   [BUILD_EXE.md](BUILD_EXE.md)) and verify deep-link activation and
   sidecar lifecycle on clean Windows installs.
3. **Plan mapping:** keep Free/Pro/Team entitlements from the
   account service in sync with hub limits, including downgrade
   behaviour for existing employee keys.
4. **Team features:** Video Kit, research tooling, payment webhook
   automation, and OS keychain binding for the hub master key.
5. **LocalBotz Model:** a fine-tuned house model is on the roadmap.

## LocalBotz Python app integration
The Python application (`webginet-sys/localbotz` — bots,
office/documents, routines, voice, WhatsApp, smart routing) consumes
the same hub API, so routing logic lives in one place:
1. Ship `hub/` + engine alongside v1's `app.py`; start hub on
   127.0.0.1:18722 from v1's launcher (`start.bat`/`install.bat`
   flow) with merged env + per-launch token; hub data under v1 data dir.
2. Smart routing (`docs/routing.md` in v1): keep the free/premium
   decision, but send "premium" to hub alias `hub-quality` and
   "free" to `hub-cheap` (LocalBotz Engine/Ollama/Magnitude) instead
   of direct provider calls — one place for keys/failover/budgets.
3. Providers settings in v1: replace per-provider key fields with a
   Hub section (open dashboard, alias picker per bot); keep legacy
   keys read-only during migration.
4. Bots/templates: bot model field accepts `hub:hub-cheap|fast|quality`;
   routines/office/WhatsApp inherit routing automatically.
5. Installer: include the hub files and Node runtime in the Inno
   Setup script and GitHub Actions build, and add the engine models
   directory to the data-folder choice.

## Desktop and Python applications

The Tauri desktop app is the flagship product; the Python app serves
scripting and server-style deployments. Both share the Creator Hub
core and the LocalBotz Engine, so provider routing, budgets and
usage reporting behave identically across the two.
