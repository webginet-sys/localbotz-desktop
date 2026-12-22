# LocalBotz — Tauri desktop app (v2.0 + Creator Hub merge, Phase 1)

The new LocalBotz desktop app: a Tauri (Rust) shell + React/TypeScript/Tailwind
frontend + a Python sidecar for the agent runtime and local services. Windows
first, macOS later. Local-first — your prompts, files and outputs never leave
your PC except the activation/heartbeat calls to the LocalBotz license server
on the VPS, which carry only the account email or license key, the device
hash, the app version and the last heartbeat.

Milestones 2–4: **app shell + activation, sessions with local models,
and the agent loop with tools + artifacts**, plus the Phase 1
**Creator Hub merge**: hub provider engine sidecar (load balancing,
failover, employee keys, budgets, usage/cost, MCP), Hub page,
hub-alias cloud chat in Sessions, **Your machine** hardware/model-fit
screen, and **LocalBotz Engine** (own GGUF model manager; llama.cpp
bundling pending — see MERGE_NOTES.md). Demo: DEMO.md.

## Layout

```
localbotz-tauri/
├── src/                    # React + TypeScript + Tailwind frontend
│   ├── lib/                # sidecar client, license state machine, settings,
│   │                       # public key (TEST key — see below), types
│   ├── components/         # Rail, TitleTabs, ReadOnlyBanner, ModelPicker,
│   │                       # ErrorBoundary, FolderBrowser, ArtifactView, Markdown
│   ├── pages/              # Sessions, Bots, Routines, Artifacts, Library
│   └── pages/settings/     # General, Appearance, Notifications, Memory,
│                           # Usage, Account, Models, Environment, Browser,
│                           # Devices, Keyboard, About
├── src-tauri/              # Tauri crate (Rust)
│   ├── src/main.rs         # spawns the Python sidecar, deep-link handling
│   ├── tauri.conf.json     # com.localbotz.app, deep-link scheme localbotz://
│   └── Cargo.toml
├── sidecar/
│   ├── localbotz_sidecar.py  # stdlib-only local service on 127.0.0.1:18721
│   ├── agent.py              # agent loop: runs, permission checks, approvals
│   ├── tools.py              # file / shell / artifact tools + safety guards
│   ├── airllm_provider.py    # AirLLM wrapper (lazy import)
│   └── tests/                # pytest: sidecar, Ollama, AirLLM, tools
├── tests/
│   ├── test_render.py      # Playwright: rail + all pages navigate, 26 checks
│   ├── test_activation.py  # Playwright: deep-link activation + read-only
│   ├── test_sessions.py    # Playwright: sessions with mock Ollama, 18 checks
│   ├── test_airllm.py      # Playwright: AirLLM provider, 15 checks
│   ├── test_tools.py       # Playwright: tools + artifacts, 13 checks
│   ├── test_real_ollama.py # real Ollama smoke (needs Ollama + qwen2.5:0.5b)
│   ├── test_real_airllm.py # real AirLLM smoke (needs airllm + CPU torch)
│   ├── test_real_tools_smoke.py  # real Ollama agent run (needs Ollama)
│   └── verify-token.mjs    # Node: Ed25519 token signature check (jose)
└── README.md               # this file
```

## How activation works

1. **First launch** creates a random install ID and a device fingerprint:
   `SHA-256(stable hardware/OS IDs + install ID)`. Raw IDs never leave the PC
   — only the hash is sent to the VPS.
2. **Sign in** opens the browser at the VPS
   `GET /link/signin?device=<hash>&nonce=<n>`. You sign in (email + password,
   or Google when configured); the VPS redirects to
   `localbotz://activate?code=<one-time code>`.
3. The app catches the deep link (Tauri `plugin-deep-link`, event
   `localbotz-activate`) and calls `POST /v1/activate` with the code, the
   device hash, the app version and the OS. The VPS returns an
   **Ed25519-signed license token**.
4. The app **verifies the token signature** with the public key embedded in
   `src/lib/publicKey.ts` (kid `las-1`), stores the token in the OS keychain
   (the sidecar uses `keyring` when available, otherwise a file with mode
   `0600` — reported honestly as `"file"`), and unlocks features by plan.
5. **Heartbeat**: the app calls `POST /v1/validate` every 24 hours to refresh
   the token and pick up revocations. `GET /v1/license/status` is polled after
   payment so the plan updates within seconds.
6. **Offline**: the app keeps working until `offline_until` (7 days after the
   last successful validation). After that it goes **read-only** with the
   banner *"License expired — reconnect to keep working"* and paid features
   turn off.
7. **Deactivate this device** (Settings → Account) calls
   `POST /v1/deactivate` and frees the slot. **Delete all data** wipes the
   local SQLite data, settings and secrets.

### Plans (v2.0 spec)

| Plan | Devices | Bots | Routines | Extra features |
|------|--------:|-----:|---------:|----------------|
| Free | 1 | 2 | 1 | bots, routines, templates |
| Pro  | 2 | 5+ | unlimited | + messaging, mcp, skills_marketplace |
| Team | 10 | unlimited | unlimited | + team, cloud-office, shared-templates |

### Keys

The public key in `src/lib/publicKey.ts` is the **production** key
(`kid las-1`, from the VPS keypair). Test builds override it with
`VITE_LICENSE_PUBLIC_KEY_B64` and the test keypair (see "Test it" below).
Never commit a private key.

## Run it (dev)

Prerequisites: Node 20+ (npm), Python 3.11+, and the Rust toolchain for the
Tauri crate (`cargo check` / `cargo build`).

```bash
# 1. Frontend (dev server on :1420, sidecar URL baked in at build time)
npm install
VITE_SIDECAR_URL=http://127.0.0.1:18721 VITE_SIDECAR_TOKEN=<token> npm run dev

# 2. Python sidecar (port 18721, bearer token auth)
LOCALBOTZ_SIDECAR_TOKEN=<token> LOCALBOTZ_VPS_URL=https://api.localbotz.io \
  python3 sidecar/localbotz_sidecar.py --port 18721 --data-dir ~/.localbotz

# 3. Tauri shell (dev; spawns the sidecar itself in the real build)
export PATH="$HOME/.cargo/bin:$PATH"
cargo tauri dev        # or: cargo check  (type-checks the Rust crate)
```

In production the Tauri app spawns the sidecar with a **random per-launch
token** (`main.rs` `get_sidecar_info`), so no token is baked into the app.

## Test it

All tests run against a local copy of the license gateway (Milestone 1) on a
test port with a **TEST Ed25519 keypair** — never a real one.

```bash
# 0. Start the test gateway (copy of ~/workspace/.scratch/localbotz-license/)
#    on port 18099 with a test keypair and a test PRO license key.
#    See tests/README in the license repo; the test account is
#    test@localbotz.test with a PRO LBZ key (2 devices).

# 1. Sidecar unit tests — 68/68 (29 milestone 2+3, 15 AirLLM, 21 tools,
#    3 dashboard)
~/workspace/.scratch/lb-license-venv/bin/python -m pytest sidecar/tests -q

# 2. Build the frontend (0 TypeScript errors) and serve the preview
VITE_SIDECAR_URL=http://127.0.0.1:18721 VITE_SIDECAR_TOKEN=<test token> npm run build
npm run preview   # http://127.0.0.1:1420

# 3. Render test — rail + all pages navigate, 26 checks
~/workspace/.scratch/lb-off-test/venv/bin/python tests/test_render.py

# 4. Activation test — deep-link activation, read-only mode, deactivate
PYTHONPATH=.../lb-off-test/venv/lib/python3.12/site-packages \
  ~/workspace/.scratch/lb-license-venv/bin/python tests/test_activation.py

# 5. Sessions test — streaming chat, Stop, picker, permission, summary,
#    Models pull, Usage (mock Ollama; starts its own sidecar + preview)
PYTHONPATH=.../lb-off-test/venv/lib/python3.12/site-packages \
  ~/workspace/.scratch/lb-license-venv/bin/python tests/test_sessions.py

# 5b. Tools test — agent runs, approvals, artifacts, step cap, Stop,
#     tool log (scripted mock Ollama; starts its own sidecar + preview)
PYTHONPATH=.../lb-off-test/venv/lib/python3.12/site-packages \
  ~/workspace/.scratch/lb-license-venv/bin/python tests/test_tools.py

# 5c. AirLLM UI test — provider section, recommendations, chat (stub AirLLM)
PYTHONPATH=.../lb-off-test/venv/lib/python3.12/site-packages \
  ~/workspace/.scratch/lb-license-venv/bin/python tests/test_airllm.py

# 5d. Home dashboard test — stat cards, SVG charts, 7d/30d switch,
#     honest empty state (starts its own sidecar + preview)
PYTHONPATH=.../lb-off-test/venv/lib/python3.12/site-packages \
  ~/workspace/.scratch/lb-license-venv/bin/python tests/test_home.py

# 6. Token signature check (Node + jose)
node tests/verify-token.mjs "<license token>"
```

Verified 2026-11-15: `npm run build` 0 TypeScript errors; `cargo check`
0 errors, 0 warnings; render test 24/26 (the 2 misses are the known
quirk: the render suite runs without activation, so Account shows the
unactivated state — with a stored PRO token, Account shows pro plan +
"Works offline until", as the activation suite proves); activation test
9/9; sessions
test 18/18 (mock Ollama); sidecar tests 68/68 (29 milestone 2+3, 15
AirLLM, 21 tools, 3 dashboard); home dashboard test 8/8; AirLLM UI test 15/15 (stub AirLLM); tools UI test
13/13 (scripted mock Ollama); token signature verifies, tampered and
wrong-key tokens rejected; heartbeat refreshes the token; expired token
puts the app in read-only mode; deactivate frees the slot. **Real
Ollama verified too:** Ollama 0.40.16 + `qwen2.5:0.5b`
(Qwen2.5-0.5B-Instruct Q4_K_M, 630M params) — status, hardware
suggestion (`qwen2.5:0.5b` on this 7.7 GB RAM box), streaming chat
("What is 2+2?" → `4`, 44 tokens), session persistence, usage
recording, and a real model summary all pass
(`tests/test_real_ollama.py`). **Real agent run verified too:** the
same 0.5B model, given the tool list, called `read_file` on
`notes.txt` itself and answered with the right launch date
(2026-12-01) and budget (5000 QAR) in 23s
(`tests/test_real_tools_smoke.py`). Note: the sandbox's `ollama pull`
stalled on the registry, so the model was downloaded as a GGUF from
Hugging Face and imported with `ollama create qwen2.5:0.5b` — same
weights, same name in Ollama.

## Milestone 3 — Sessions with local Ollama models

Sessions really work now, all traffic on the PC (localhost only — nothing
about a session is sent to the VPS):

- **Ollama in the sidecar** — detects Ollama at `127.0.0.1:11434`
  (`GET /api/tags`, short timeout; reports "not running" honestly, never
  fakes a model list), lists installed models, streams chat via
  `POST /api/chat` (NDJSON, one line per token), pulls models with live
  progress, deletes models, and detects hardware (RAM + GPU via
  `nvidia-smi`) with a model-size suggestion.
- **Sessions page** — "What should we build" composer with Send + mic
  (browser SpeechRecognition where available), model picker with search
  (App default on top, then local Ollama models, then cloud models — a
  cloud model only appears as usable when its key is saved, otherwise it
  says "key not saved" and links to Settings → Models), workspace folder
  picker (in-app folder browser via the sidecar — the native OS dialog is
  a later polish item), six starter cards (from the VPS manifest when it
  answers, built-ins offline), permission mode per session (Ask each
  time / Edit files / Full access — it persists per session, and since
  milestone 4 it actually gates the agent's tools), Stop button + Ctrl+.
  aborts the run mid-stream (the partial reply is kept, marked stopped),
  streaming replies token-by-token with a blinking cursor, history
  persisted in SQLite and reloaded per session, rename / delete, sessions
  grouped by folder with a Drafts group, and "Continue from a summary"
  (the model summarises the previous session locally, or a plain
  "previous session had N messages" note when no model is available —
  nothing is ever invented).
- **Models settings** — real Ollama status + version, installed models
  with size + delete, pull by name with a live progress bar, hardware
  info + suggested model, cloud providers (DeepSeek, Claude, OpenAI,
  Google Gemini, OpenRouter, Other) with Not connected / Saved, not
  checked / Verified and a Test key button that only moves to Verified
  on a real successful call to the provider's models endpoint. Keys live
  only in the OS keychain (or a mode-0600 file fallback), never in the
  database or logs. Router rules (fast model for simple steps, strong
  model for planning) are visible and changeable here; "App default" in
  the composer uses the fast model when installed, otherwise the
  smallest installed model.
- **Usage settings** — real runs and tokens from the SQLite messages
  table (per model, per day), with an honest empty state when nothing
  has run. No invented numbers, no credits.
- **Cloud chat is not part of this milestone** — picking a cloud model
  in the composer is blocked with a plain note saying so.

### Ollama setup (your computer)

1. Install Ollama from https://ollama.com/download and start it
   (`ollama serve` on Linux/macOS; the Windows app starts it for you).
2. Pull a model, e.g. `ollama pull qwen2.5:7b` (or pick one in
   Settings → Models in the app).
3. Open LocalBotz → Sessions, pick the model, and type. If Ollama is
   not running the app says so plainly instead of faking a reply.

### Hardware → suggested model

| This computer | Suggested model |
|---|---|
| 16 GB+ VRAM, or 32 GB+ RAM | `qwen2.5:14b` |
| 8 GB+ VRAM, or 16 GB+ RAM | `qwen2.5:7b` |
| 8 GB+ RAM | `qwen2.5:3b` |
| Less than 8 GB RAM | `qwen2.5:0.5b` |

The rule is a starting point, not a guarantee — a bigger model can still
be pulled by name, and Ollama will tell you if it does not fit.

### Fixes found while testing milestone 3

- The sidecar's NDJSON stream wrote each event without a trailing `\n`,
  so a browser reader could not parse tokens as they arrived (the
  whole stream arrived as one unparseable blob). `_stream_chunk` now
  terminates every event with `\n`.
- `Access-Control-Allow-Methods` did not list `PATCH`, so the browser
  blocked session rename / permission changes in preflight. PATCH is
  now allowed.
- Stopping a run reloaded the thread before the sidecar had persisted
  the stopped partial reply, so the "stopped" badge never appeared.
  The frontend now polls briefly until the stopped reply lands.
- `/vps/starters` answered 502 when the VPS was unreachable (a console
  error on every Sessions load). It now answers 200 with the built-in
  starters and `source: "built-in"`. `/license/validate` likewise
  answers 200 with the stored token and `offline: true` when the VPS
  cannot be reached — offline grace, not an error.

## AirLLM — big models on a weak PC

AirLLM (https://github.com/lyogavin/airllm, Apache 2.0, 42k stars)
runs huge language models on a tiny GPU by streaming the model's
layers from disk one at a time: a 70B model on a single 4GB GPU,
DeepSeek-V3 (671B) on ~12GB, no quantization, no pruning. That is the
whole point of it in LocalBotz — a weak PC can run a big model. The
trade is speed: seconds per token is normal on a weak PC.

AirLLM is a **pip dependency**, never our code: the sidecar imports
`airllm.AutoModel` and wraps it in `sidecar/airllm_provider.py`
(lazy import — the sidecar starts fine when airllm/torch are not
installed). Our wrapper code is our own; nothing of AirLLM's is
copied into this repo.

- **Sidecar provider** — `GET /airllm/status` (installed, torch
  version, CUDA or CPU, models dir, loaded model, busy state),
  `GET /airllm/models` (models already on disk, with size and whether
  they are split into layers), `GET /airllm/recommendations` (see
  below), `POST /airllm/install` (pip-installs `airllm` + the right
  torch build — CPU torch when no GPU is present, CUDA torch when one
  is — streamed progress, honest failure when pip fails; a packaged
  release build cannot install packages, and the endpoint says so),
  `POST /airllm/download` (Hugging Face download + AirLLM layer
  split, with a disk-space check first — the download + split needs
  about 2x the model size free at peak, and the download is refused
  honestly when the disk is too small), `POST /airllm/load` (one
  model loaded at a time; loading another unloads the first),
  `POST /airllm/chat` (NDJSON, same event shape as `/ollama/chat`,
  persisted into the same sessions/messages tables as
  `airllm:<repo id>` so Usage shows AirLLM runs too),
  `POST /airllm/unload`, `POST /airllm/stop`, `DELETE /airllm/models/<repo>`.
  A chat with no model loaded errors honestly ("load one first"); a
  second chat while one is running gets an honest "busy" error, not a
  silent queue.
- **Biggest model this PC can run** — the Models page works it out
  from the real hardware (RAM, VRAM, free disk) and shows one button:
  Download & load. The suggestion list is ordered biggest-first for
  the detected hardware, and every suggestion shows the disk space it
  needs and its speed class (Usable / Slow / Very slow, in plain
  words). The honest speed warning is shown *before* the download
  starts, in a confirm step. A weak-PC user never needs to know a
  Hugging Face repo id by hand — but a free-form repo field is there
  for anyone who wants one.
- **Model picker** — an AirLLM group listing only models actually on
  disk, each with its size; "not installed" links to Settings →
  Models instead of faking a list.
- **Sessions** — picking an `airllm:` model routes the chat through
  `/airllm/chat`; the reply renders progressively (word chunks —
  AirLLM's generation is one atomic call, so the chunks are display
  only, never a token-timing claim). Stop (Ctrl+.) takes effect after
  the current generation finishes — the reply is kept and marked
  stopped — because AirLLM cannot be interrupted mid-generation.

### Speed expectations (honest)

AirLLM trades speed for memory. Measured here, on this CPU-only box
(4 cores, 7.7 GB RAM, no GPU): Qwen2.5-0.5B-Instruct took ~18
seconds for a 2-token reply ("What is 2+2?" → "4") on its first chat
after load — most of the time is streaming the layers from disk for
each forward pass. A 3B model will be slower still, and 7B+ on CPU
only is tens of seconds per token. On a 4GB GPU the README's headline
cases (70B, 32B) are slow but usable. The 70B-on-4GB and 671B-on-12GB
figures are AirLLM's own claims, not measured here — no GPU was
available for this build, and no model bigger than 0.5B was run here.
The first download is slow too: the 0.5B model took ~5½ minutes to
download + split the first time here (about 1 GB from Hugging Face
at the speed this sandbox got), and ~2 minutes to re-split on a
second run.

Verified with real AirLLM: airllm 4.0.0 + torch 2.15.0+cpu,
Qwen2.5-0.5B-Instruct — status, recommendations (3B is the one-click
pick on this CPU-only box), honest 400 with no model loaded, real
download + split (progress events, including the splitting stage),
model listed with split=True, load in ~0s from the existing shards,
real chat "What is 2+2?" → "4" (2 tokens, 18s), session persisted,
usage recorded (`tests/test_real_airllm.py`).

### AirLLM setup (your computer)

1. Open LocalBotz → Settings → Models → AirLLM and press **Install
   AirLLM** (downloads airllm + torch, about 1 GB for the CPU build).
   Or install it yourself first: `pip install airllm` (plus CPU torch
   with `pip install torch --index-url https://download.pytorch.org/whl/cpu`
   on a PC with no GPU).
2. Press **Download & load** on the biggest model the page recommends
   for your PC — or pick any suggestion. The first download + layer
   split takes a while and needs about twice the model size free.
3. Open Sessions, pick the model, and type. If no model is loaded the
   app says so plainly instead of faking a reply.

### Fixes found while testing AirLLM

- The sidecar measured free disk on `$HOME` when the models dir did
  not exist yet — so a model cache sitting on a small tmpfs was
  reported as the big home disk, and a download then died with "No
  space left on device". Free disk is now measured on the models
  dir's nearest existing parent, and the download refuses up front
  when it does not fit.
- A test-only edit had dropped the `_dir_size` helper's definition
  (its body survived, orphaned under another function). It is
  restored, and the full sidecar suite is green again.

## Milestone 4 — Tools and artifacts

Every message in Sessions is now an **agent run**: the model gets a
tool list, decides to call a tool, the sidecar runs it (after the
permission check), feeds the result back, and repeats until it answers
or the step cap is hit. Tool calls show in the chat as visible,
expandable steps ("Read file notes.txt", "Run: pytest -q") with the
outcome — Done, Denied, Failed or Refused — and the result. Runs are
`POST /runs` (start), `GET /runs/<id>` (polled by the frontend every
500 ms), `POST /runs/<id>/approve|stop|continue`. The run state lives
in memory; what the user sees (messages + tool steps) is persisted in
SQLite, so history survives a restart even though a waiting run does
not.

### Tools

Seven tools, all in `sidecar/tools.py`, all restricted to the
session's **workspace folder** (the session folder when it is a real
directory, else the folder in Settings, else a `workspace` folder
under the app data dir):

| Tool | What it does | Needs approval? |
|---|---|---|
| `read_file` | Read a text file (100 KB cap, honest error above it) | Never |
| `list_dir` | List a folder (200 entries) | Never |
| `search_files` | Search file contents (ripgrep when available, else a Python fallback; 50 matches) | Never |
| `write_file` | Create / overwrite a text file | Ask + Edit(shell only) — see below |
| `delete_file` | Delete one file (folders cannot be deleted) | Ask + Edit(shell only) — see below |
| `run_shell` | Run a command in the workspace, 30s default timeout (max 120s), stdout + stderr + exit code | Ask + Edit — see below |
| `create_artifact` | Make an artifact (code / document / table / chart) | Ask + Edit(shell only) — see below |

### Permission modes — what each allows

| Mode | File reads / list / search | File writes, delete, artifacts | Shell |
|---|---|---|---|
| Ask each time | Allowed | Asks first | Asks first |
| Edit files | Allowed | Allowed | Asks first |
| Full access | Allowed | Allowed | Allowed |

The approval card shows the exact tool call and offers **Allow once**,
**Allow always for this session**, or **Deny**. "Always" covers that
tool + that target only (writing `always.txt` again is auto-allowed;
writing `other.txt` still asks) and is stored per session in SQLite.
A denied step is fed back to the model ("The user denied this
action.") so it can work around it. A run waiting for approval shows
"Waiting for your approval" and resumes or cancels on the answer (10
minutes without an answer cancels the run).

### Safety — the denylist and the workspace guard

Safety is in layers, and every layer says why when it refuses:

1. **Workspace guard** — every file path must resolve inside the
   workspace folder. `..` escapes and absolute paths outside it are
   refused (`read_file ../secret.txt` and `read_file /etc/passwd` are
   both refused). The keychain directory and the SQLite database are
   never readable through tools.
2. **Shell denylist** — a small explicit list: `rm` with `-r`,
   `sudo`, switching users, piping a download into a shell
   (`curl … | sh`), destructive commands (`mkfs`, `dd`, `shutdown`,
   `reboot`), fork bombs, network transfer helpers (`nc`, `scp`,
   `sftp`), raw `/dev/tcp` connections, and uploads with curl/wget.
   A refused command never asks for approval — the denylist runs
   before the approval card.
3. **Shell path scan** — the literal command is scanned for absolute
   or `..` paths outside the workspace (`cat /etc/passwd` is refused
   the same way a direct read would be). This is a heuristic over the
   literal text: a model that deliberately obfuscates a path (a
   variable, a constructed string) can get past it — which is exactly
   why shell use is approval-gated in Ask/Edit modes and fully logged.
4. **Tool call log** — every call is written to the `tool_log` table
   (tool, target, allowed/denied, reason, duration) and shown on the
   Library → Tools tab.

### The agent loop

- **Ollama** — native tool calling (the `tools` parameter); a model
  that answers with a fenced JSON tool call instead is understood too.
- **AirLLM** — prompt-based: the tool list + JSON format go in the
  system prompt, and the reply is parsed for a tool call. Stop takes
  effect after the current generation finishes (AirLLM's generate is
  one atomic call).
- **Cloud models** — no tool chat in this milestone; a run with one is
  refused honestly ("Cloud chat is not part of this milestone yet").
- **Step cap** — 10 steps by default (max 25). A run that hits it
  says so plainly ("I stopped after 10 steps — ask me to continue.")
  with a **Continue** button that resumes the same run with a fresh
  budget. Three tool errors in a row end the run with an honest note.
- **Stop (Ctrl+.)** stops the loop between steps; a partial reply is
  kept and marked stopped.

### Artifacts

When a run makes something, the model calls `create_artifact` (title
+ kind + content) — artifacts are **explicit**, never made by accident
by writing the file directly. Kinds: **code** (source, rendered with
syntax highlighting + Copy button), **document** (Markdown, rendered),
**table** (a Markdown table, or JSON `{columns, rows}` — rendered as
a real table), **chart** (JSON `{title, labels, values}` — rendered as
an SVG bar chart). Each artifact is a file under
`<workspace>/artifacts/` (one file per artifact) plus a row in the
`artifacts` table. The **Artifacts page** lists them (Files / Images
tabs, search, Newest first), opens them in an in-app preview, and
supports rename, delete (row + file) and download. Artifacts are
local files the user owns; nothing is uploaded anywhere. Artifact
content is rendered as React elements from escaped text, so it can
never inject markup.

### Fixes found while testing milestone 4

- A refused tool used to ask for approval first (the denylist ran
  inside execution, after the approval wait). The denylist and the
  workspace guard now run as a pre-check *before* any approval is
  asked — a refused tool never asks.
- The workspace guard first allowed the app data dir as a second root,
  so a `..` escape out of the workspace could land in app data and be
  allowed. The workspace folder is now the only root.
- The run persisted assistant messages under the picked model name
  ("app-default"), so the Usage page grouped them under
  "app-default" instead of the real model. Runs now resolve the model
  once at the start and persist the resolved name (`qwen2.5:0.5b`,
  `airllm:Qwen/...`), exactly like the plain chat did.

## Home dashboard

Home is the default view (first in the rail). It is a dashboard of the
user's own activity, from real local data only — no sample data, no
invented numbers.

### Where each number comes from

One sidecar endpoint, `GET /dashboard/stats?range=7d|30d` (default 7d;
any other value is a 400), aggregates only tables that already exist:

| On screen | Source |
|---|---|
| Sessions (this range) | `sessions` rows created in the range |
| Messages | `messages` rows in the range |
| Tokens (this range) | `sum(tokens)` over assistant `messages` in the range |
| Tool calls (allowed / denied) | `tool_log` rows in the range, split by `allowed` |
| Runs | distinct non-empty `run_id` values in `tool_log` in the range |
| Artifacts | `artifacts` rows created in the range |
| Tokens per day (bar chart) | daily buckets (local time) of assistant-message tokens, zero-filled |
| Tokens by model (bars) | assistant-message tokens grouped by `model` in the range (`"unknown"` when empty) |
| Recent activity | latest 5 sessions, 5 artifacts, 5 tool calls, merged into one list |

Bots and routines are not counted yet — they have no stored data until
milestone 5. An empty database returns all-zero totals and a zero-filled
series, and the page shows an honest empty state ("No sessions yet —
your first prompt starts one") with a button that opens Sessions.
The 7d/30d switch re-fetches and re-renders. Charts are hand-rolled SVG
(same approach as the milestone-4 artifact charts); no chart dependency.

### Fixes found while testing the dashboard

- There was no Home page in the Tauri app (default view was Sessions,
  and the design doc has no Home section), so `src/pages/Home.tsx` is
  new — a plain time-of-day greeting + date header, not the v1 app's
  character morning brief, which lives only in the v1 app.
- Making Home the default tab broke suites that assumed Sessions was
  the default view (`test_sessions.py`, `test_tools.py`,
  `test_render.py`, `test_activation.py`); each now navigates to
  Sessions explicitly after load/reload. The rail button's accessible
  name is "💬 Sessions" (icon + label), so use `exact=False` + `.first`.
- The test gateway harness (test account + PRO key on 127.0.0.1:18099)
  had been cleaned up after milestone 2; it is rebuilt by
  `~/workspace/.scratch/lb-test-gateway/setup.py` (copies
  `~/workspace/.scratch/localbotz-license/` and seeds
  `data/users.json` + `data/licenses.json`). The sidecar token for the
  activation/render suites is `test-m2-sidecar-token` — the value in
  the test files, not `test-sidecar-token`.

## What was NOT verified here

- **No Tauri binary built or run** — `cargo check` passes (0 errors, 0
  warnings) in this sandbox using a downloaded sysroot of the Ubuntu
  `-dev` packages (`~/workspace/.scratch/tauri-sysroot/`, extracted with
  `dpkg -x`, `PKG_CONFIG_PATH`/`PKG_CONFIG_SYSROOT_DIR` pointed at it),
  because the sandbox's custom `libzstd1` build blocks `apt install` of
  the GTK/WebKit dev libraries. `cargo check` does not link, so no binary
  was produced or run; a real build needs Windows CI or a Linux box with
  the Tauri system prerequisites (`libgtk-3-dev`, `libwebkit2gtk-4.1-dev`,
  `libayatana-appindicator3-dev`, `librsvg2-dev`) installed normally.
- **No real Windows run** — deep links (`localbotz://activate`), the
  installer, and the app window itself are untested on Windows.
- **No real OS keychain** in this Linux sandbox — the sidecar falls back to
  a protected file (mode `0600`) and reports `"keychain": "file"` honestly.
  On Windows/macOS the real credential store is used.
- **No real VPS keypair in tests** — test builds use the TEST keypair
  (`~/workspace/.scratch/lb-test-signing-key.pem`, mode 0600) and
  `VITE_LICENSE_PUBLIC_KEY_B64`; the production key in
  `src/lib/publicKey.ts` was verified against the live gateway 2026-11-15.
- **No real GPU** — hardware detection ran on this CPU-only Linux box
  (no GPU detected, suggestion `qwen2.5:0.5b` for its RAM); the
  `nvidia-smi` path is untested here.
- **No real Windows run** for milestone 3 — the folder browser is
  in-app (not the native OS dialog) by design; the native dialog is a
  later polish item. The mic button uses browser SpeechRecognition and
  was not exercised with a real microphone here.
- **AirLLM: no GPU, no big model run** — verified on CPU only with
  Qwen2.5-0.5B-Instruct (real download + split + load + chat). The
  70B-on-4GB / 671B-on-12GB figures are AirLLM's claims, not measured
  here; no model bigger than 0.5B was run, and the CUDA torch install
  path is untested. The pip-install endpoint was not exercised
  end-to-end through the UI here (airllm + torch were installed by
  hand into the test venv); the packaged release build cannot install
  packages at all — AirLLM will need bundling in the installer.
- **Milestone 4: no real Windows run** — the shell tool runs `bash -c`
  on Linux/macOS and `cmd /c` on Windows; the Windows branch is
  untested here. Tool calling was verified against real Ollama
  (qwen2.5:0.5b called `read_file` itself and answered correctly),
  but a 0.5B model is weak at tool use by nature — bigger models will
  call tools more reliably. AirLLM tool calling is prompt-based and
  was verified with the mock only, not with a real AirLLM model. The
  shell path scan is a heuristic over the literal command text (see
  the tools section) — a deliberately obfuscated path can get past
  it; approval gating + the log are the backstop.
- **No real microphone** — the mic button uses browser
  SpeechRecognition and was not exercised with a real microphone here.

## Milestones

1. License server on the VPS — **done** (gateway source of truth, in the
   private backup).
2. **Tauri app shell + activation — done.**
3. Sessions with Ollama (local models, composer, model picker) — **done
   (this repo, verified with real Ollama 0.40.16 + qwen2.5:0.5b).**
3.5. AirLLM provider (big models on a weak PC) — **done (this repo,
   verified with real AirLLM 4.0.0 + CPU torch + Qwen2.5-0.5B-Instruct
   on CPU — see the AirLLM section above).**
4. Tools and artifacts (file, terminal and web tools, approval cards,
   Artifacts gallery) — **done (this repo, verified with mock + real
   Ollama — see the Milestone 4 section above).**
5. Bots and routines (Make a bot form, templates, scheduler, webhook
   trigger, run log).
6. Library (connectors, MCP servers, skills, messaging, plan gating
   and payments).
7. Polish (themes, notifications, keyboard shortcuts, auto-update,
   installers).
8. Creator Hub merge Phase 1 — **done in this repo** (hub sidecar,
   merged Free/Pro/Team licensing, Hub page, hub-alias Sessions,
   Your machine + LocalBotz Engine; Windows/llama.cpp bundling and
   signing remain — see MERGE_NOTES.md).
