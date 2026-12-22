# Creator Hub → LocalBotz merge — Phase 1

One product: **LocalBotz** is the desktop app customers see and buy.
**Creator Hub** is the provider engine inside it (providers, load
balancing, failover, employee keys, budgets, usage/cost, MCP, jobs).
**LocalBotz Engine** is our own local inference (open GGUF models via
llama.cpp) so customers need no Magnitude/Ollama/LM Studio — those
stay optional external providers. David's VPS license + Free/Pro/Team
plans are the selling system. Official provider APIs only; no
consumer-login pooling, no proxies, no limit evasion.

## What was integrated

### Creator Hub sidecar (`hub/`)
- Copied from Creator Hub v0.4: `server.js`, `src/`, `public/`
  dashboard, `mcp-server.js`, `test/` (91 checks). Excluded: data,
  seller tools/keygen, private keys, Electron packaging.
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
  dashboard link); legacy keychain keys kept with honest note that
  chat keys belong in the Hub.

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
  Q4 size + context estimates labeled). On David's OMEN (GTX 1070
  Max-Q 7.9 GB, 32 GB RAM): 4B–8B run well, Gemma 4 12B / Qwen 14B
  offload, 70B too big.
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
- Backend honesty: real inference needs llama-cpp-python or a bundled
  llama-server; `LOCALBOTZ_ENGINE_MOCK=1` is a labeled mock for
  tests. No fake inference anywhere.
- **Per-model settings (phase 1.1):** each catalog model keeps its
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

### Usage analytics (phase 1.2)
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

### About / Updates (phase 1.2)
- Settings → About: app + Creator Hub + Engine versions, data/config
  folder path with Open-folder (fixed path only), links
  (localbotz.io, both GitHub repos, releases), licences incl. open
  models + llama.cpp attribution.
- Update check queries **GitHub Releases**
  (`webginet-sys/localbotz-desktop`) via sidecar
  `GET /updates/github?channel=latest|beta`: states
  checking/up-to-date/update-available/no-releases/error+retry;
  offline is an honest error, never "up to date"; nothing downloads
  or installs automatically. Auto-check toggle + Latest/Beta channel
  persisted in settings. The existing signed VPS manifest check
  (`/vps/updates`) is unchanged.

### Models page (phase 1.3)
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

### Connections page (phase 1.4)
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

## Tests (this sandbox, 2026-12-22)
- Hub: `npm run test:hub` — **103/103 passed** (91 + 12 usage-analytics seeded/endpoint checks).
- Frontend: `npm install --ignore-scripts && npm run build` — passed.
- Python: hub integration (merged plan gating + mock-provider chat
  via alias + engine provider) and machine/engine tests incl.
  per-model settings, GitHub-update state logic (mocked releases),
  HF parse/fit/best-quant, custom models/folders/delete, Connections
  detection + JSON/TOML config backup/restore round-trips —
  **29/29 passed** (pytest: test_machine_engine,
  test_hub_integration, test_updates_github,
  test_models_connections).
- Sidecar suite (pytest in a venv with PyJWT/cryptography/keyring):
  165 passed, 2 skipped, 3 failed, 12 errors (+3 collection errors)
  — all pre-existing: missing license-signing-key fixtures in this
  sandbox and one stale cloud-chat wording assertion; none in the
  phase 1.2–1.4 code.
- Rust: **not compiled** — no cargo toolchain in this sandbox.
  `main.rs` follows the existing sidecar spawn pattern; run
  `cargo check` / a Windows Tauri build before release.

## Remaining (honest list)
1. **Node runtime bundling**: packaged app currently needs Node 18+
   on the PC for `hub/server.js` (`LOCALBOTZ_NODE` overrides path).
   Bundle Node SEA/pkg binary or ship node.exe in the installer.
2. **llama.cpp bundling (Windows)**: ship prebuilt llama-server
   (CPU + Vulkan + CUDA variants) or llama-cpp-python wheels in the
   sidecar package; pick variant by detected GPU; include licenses
   (llama.cpp MIT + each model license); test on David's OMEN
   (GTX 1070 Max-Q — Vulkan/CUDA build) with a real 8B GGUF.
3. Windows build + code signing (SmartScreen), NSIS/MSI with hub +
   engine resources; verify deep-link activation + both sidecars
   spawn/kill on real Windows.
4. VPS plan verification: confirm Free/Pro/Team claims from the live
   gateway map to hub limits; decide downgrade behavior for existing
   employee keys (currently grandfathered by seat logic).
5. Video Kit + YouTube research (Team features), payment webhook
   auto-issue, DPAPI/keychain binding for hub master key.
6. Fine-tuned "LocalBotz Model" — roadmap only, not started.
7. v1 integration (below).

## Phase 2 plan: LocalBotz v1 (Python app) integration — docs only
v1 (`webginet-sys/localbotz`) is the fuller sellable app today
(bots, office/documents, routines, voice, WhatsApp, smart routing,
Inno Setup installer, localbotz.io). It can consume the same hub API
without forking hub logic:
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
5. Installer: add hub files + Node runtime (or SEA binary) to the
   Inno Setup script and GitHub Actions build; add engine models dir
   to the data-folder choice.
6. Verify exact v1 filenames/endpoints against the repo before
   editing (this plan is from its public README; v1 was not modified
   in phase 1).

## v1 vs v2 (why phase 1 targeted desktop)
v2 Tauri shell + VPS activation is the long-term product and lacked
cloud chat (hub fills it). v1 is faster to sell/office use today and
can consume the same hub in phase 2. Hub core stays shared/portable.
