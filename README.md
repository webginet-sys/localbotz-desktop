<p align="center">
  <img src="assets/banner.svg" alt="LocalBotz — Your private AI team on your own computer" width="100%">
</p>

<h1 align="center">LocalBotz</h1>

<p align="center"><strong>Your private AI team on your own computer.</strong></p>

<p align="center">
  <a href="https://github.com/webginet-sys/localbotz-desktop/releases"><img src="https://img.shields.io/badge/Download-Windows%20installer-0ea5e9?style=for-the-badge&logo=windows" alt="Download for Windows"></a>
  <a href="https://www.webginet.com"><img src="https://img.shields.io/badge/Website-www.webginet.com-14b8a6?style=for-the-badge" alt="Webginet website"></a>
  <a href="https://localbotz.io"><img src="https://img.shields.io/badge/Product-localbotz.io-0f766e?style=for-the-badge" alt="LocalBotz product site"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=for-the-badge" alt="MIT License"></a>
  <a href="https://github.com/webginet-sys/localbotz-desktop/stargazers"><img src="https://img.shields.io/github/stars/webginet-sys/localbotz-desktop?style=for-the-badge&color=f59e0b" alt="GitHub stars"></a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11-334155?style=flat-square" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/Local--first-Private%20by%20design-0f766e?style=flat-square" alt="Local-first">
  <img src="https://img.shields.io/badge/Models-GGUF%20%2B%20Cloud%20APIs-7c3aed?style=flat-square" alt="GGUF and cloud APIs">
</p>

LocalBotz is a desktop AI workspace by **[Webginet Enterprise Private Limited](https://www.webginet.com)**
(product site: [localbotz.io](https://localbotz.io)).
Run capable open models on your own PC for free, route harder work to cloud
models through your own official API keys, and give every employee or coding
agent a controlled key with budgets and usage tracking — all from one app.
Your prompts, files and outputs stay on your computer.

> **Status:** Windows first. The installer is built by GitHub Actions on every
> push; grab the latest `LocalBotz-Setup.exe` from
> [Releases](https://github.com/webginet-sys/localbotz-desktop/releases) when
> published, or from the newest
> [Actions run](https://github.com/webginet-sys/localbotz-desktop/actions)
> artifact (`LocalBotz-Windows-Installer`) while releases are being set up.

## Get started

1. **Download** `LocalBotz-Setup.exe` (link above) and run it.
   Until the installer is code-signed, Windows SmartScreen may show
   “Windows protected your PC” — choose **More info → Run anyway**.
2. **Activate** with your LocalBotz account (Free plan needs no card).
3. **Pick a free local model** — open **Models → LocalBotz Picks**. LocalBotz
   reads your GPU, RAM and disk, ranks models your machine can actually
   handle, and downloads the one you choose. No API key needed.
4. **Chat and build** — ask questions, run bots, connect your coding tools,
   and watch usage and cost in the **Usage** screen.

## Why LocalBotz

- 🖥️ **Your machine, understood** — GPU/VRAM/RAM/disk detection with clear
  model-fit ratings: *Runs well*, *RAM offload (slower)*, or *Too big*.
- ⚙️ **LocalBotz Engine built in** — download, load and tune open GGUF models
  (Gemma, Qwen, Llama, Nemotron and friends) without installing separate
  model servers. Per-model thinking, system prompt, temperature and context.
- 🔀 **Hub routing with failover** — `hub-cheap` / `hub-fast` / `hub-quality`
  aliases load-balance across local and cloud providers and switch
  automatically when a provider is busy or down.
- 🎛️ **Service model settings** — pick a Main model for quality work, a
  Flash model for frequent small tasks (naming, translation, compression,
  memory), a vision-only Acceptance model that checks task/goal completion
  from screenshot evidence, and a Memory embedding model for semantic
  search. Advanced per-task overrides can follow Main/Flash, switch a task
  off, or pin a specific provider model.
- 👥 **Employee & agent keys** — every teammate or coding agent gets its own
  key with role, monthly budget, allowed models and expiry. Revoke anytime.
- 🔌 **One-click Connections** — Pi, OpenCode, Hermes, OpenClaw, Codex,
  Claude Code, Oh My Pi and Cline connect to the Hub API + MCP in one click,
  with config backup before any change.
- 🔀 **Git Accounts** — save work/personal/client git profiles and switch
  git name/email, SSH key and GitHub CLI account together, globally or per
  repository. Exact commands are previewed first and previous values are
  backed up for restore; tokens stay in `gh` / the OS credential manager
  and private keys are never read.
- 👥 **Team Chat & Broadcast** — put 2–6 agents (hub aliases or the local
  engine, each with a name and role) on one task: parallel discussion,
  draft → review → final, relay chain, or a commander that plans, delegates
  and merges. `@agent` mentions route to one agent; Broadcast compares
  answers side by side with tokens and cost per answer. Transcripts are
  saved locally and export as Markdown.
- 🧩 **Canvas workflows** — connect prompt, model, tool, video, note and
  output nodes on a simple canvas, run the graph, save/load it as JSON.
  High-risk tool nodes need explicit approval.
- 📓 **Notebook** — local Markdown notes with search.
- 🌐 **Files & Media Library** — **Spaces** collect a project's
  documents, images, videos and podcasts (with its folder, memory scope,
  skills and agents). Search and filter by space, preview documents,
  play video/audio in the app, add large files by path, and generate a
  podcast episode from a script with your own ElevenLabs/ai33 key —
  the same key saved in Video Kit. Everything stays on your PC.
- 🧠 **Advanced Agent Memory** — our own local-first memory system:
  agents remember facts, preferences, decisions, people, projects,
  tasks and lessons in a local SQLite store. Four memory types
  (episodic, semantic, procedural, and session-scoped working memory
  with TTL expiry), hybrid retrieval (embeddings + FTS5 BM25 +
  keyword + knowledge-graph boost, reranked by recency/pin/use/trust
  with explained scores), a knowledge graph of entities and relations
  extracted on save, temporal validity (supersede a fact, search
  as-of a past date), and a consolidation job (dedupe, merge
  near-dupes, episodic summaries, decay/archive, conflict detection
  — dry-run first, nightly optional). Source trust levels, a
  per-memory integrity hash (tampered rows are quarantined, never
  recalled), mandatory agent/project scope isolation, and a built-in
  recall benchmark (hit rate@k + latency). Relevant memories are
  recalled into agent/team runs, auto-captured candidates wait in a
  Review queue for your approval, and secrets are refused at save
  time. Optional external connectors (Cognee, Mem0, Zep, Letta,
  Qdrant, Chroma, Neo4j — hosted or self-hosted, your keys in the
  secret store) can mirror/import memories; local SQLite stays the
  default and source of truth. MCP tools: `memory_search`,
  `memory_add`, `memory_list`, `memory_forget` (approval-gated),
  `memory_graph`, `memory_consolidate` (dry-run unless approved),
  `memory_benchmark`.
- 🧩 **Skills & design tools** — install skill packs and design
  tools from the [localbotz-skills](https://github.com/webginet-sys/localbotz-skills)
  registry (or a local folder) into your skills folder: office
  quotations, Reels SEO, YouTube research, video scripts, CCTV checks,
  release notes, code review, client email, brand kit, thumbnails and
  more. Checksums verified, scripts never auto-run (approval first),
  selected skills inject into agent runs; MCP `skills_list` /
  `skills_get`.
- 🔗 **Add from link** — saw a skill or MCP tool in a video? Paste
  the YouTube/Facebook/GitHub/website link (or upload a file/zip),
  review a plain-language draft with safety warnings, approve to
  install. Nothing runs automatically; MCP tools stay off until you
  test and enable them. In chat, a link plus "add this skill/MCP"
  opens the same wizard.
- 🛡️ **Encrypted backup & safety** — password-encrypted (AES-256-GCM)
  export/import of config, profiles, transcripts, notes, workflows and memories.
  Provider keys are excluded by default; including the encrypted vault
  needs an explicit opt-in. Transfer the file over your LAN or USB — no
  cloud relay. An emergency-stop kill switch blocks runs and mutating
  tools, and high-risk desktop tools always ask for approval.
- 📊 **Usage & cost, clearly** — token activity heatmap, input/cached/output
  tokens, requests, generation speed, time-to-first-token, estimated spend.
- 🔒 **Private by design** — local-first; cloud calls use *your* official
  provider API keys, entered inside the app. No account pooling, no proxies,
  no borrowed logins.
- 🏢 **3D Office Dashboard** — your CRM inside a live 3D office
  (Three.js): desks, glass meeting room, call booths and lounge, with
  employee/agent avatars walking to meetings, calls and desks by real
  LocalBotz status — a visual simulation, not people tracking. Tabs for
  Office, Pipeline (drag deals between stages), Contacts, Meetings,
  Team, Tasks, Reports and Settings, day/night scene, pause/low-quality
  performance toggles, and an AI assistant with approval for writes.
- 🧑‍💼 **Office hub** — Goals tracking, Meeting Board (kanban), meetings
  with agendas/notes/action items, tasks, sales reports with charts and
  CSV export, email drafts/templates with your own SMTP/IMAP, and office
  files — all linked to spaces, goals and clients.
- 🧾 **Quotation & Invoice** — company profile (Webginet Enterprise
  Private Limited), auto-numbered quotations with items/discount/tax,
  one-click convert to invoice, payments and overdue tracking, print-ready
  export, templates for general, CCTV/security BOQ, IT services and video
  production, plus a reusable item catalog.
- 🔔 **Reminders** — natural-language quick add, repeat/snooze, and
  auto-reminders for meetings, task deadlines, invoice due dates,
  quotation expiry and goal deadlines, with bell/toast notifications.
- ✏️ **Design Drawings & AutoCAD** — drawing canvas with layers, grid,
  dimensions and symbols (CCTV cameras with view cones, NVR, network,
  floor-plan templates), PNG/SVG/print export, and DXF read/write that
  opens in AutoCAD/LibreCAD/QCAD. DWG converts through an installed
  LibreDWG/ODA converter when present — never fake files.
- 📊 **Excel & Word** — open, edit and save .xlsx and .docx in the app:
  sheets, formulas and formatting; headings, lists and tables; templates
  for letters, proposals and minutes; agent summarize/clean/draft help
  with approval; version backup on save.
- 🔌 **Integrations, CRMs & Webhooks** — connect HubSpot, Zoho, Odoo,
  ERPNext, Pipedrive and more with your own official API keys; sync
  contacts, deals and tasks with Office/Sales. Signed webhooks out to
  n8n/Make/Zapier or any URL, webhooks in turn website forms into
  leads/tasks, plus a custom REST connector builder.
- 📰 **Feed & Ideas** — a daily briefing from your goals, tasks,
  meetings, sales and reminders plus RSS feeds you add; idea cards with
  effort/impact/steps where **Run idea** creates the goal, tasks and
  board cards for you.
- 🔐 **Secure Credentials Store** — encrypted vault for site passwords
  and API keys the agent may use, masked in the UI, per-credential
  permission (allow / ask every time / never), reveal only after
  re-auth, audit log without values.
- 🛡️ **Permissions & Data Controls** — ask-for-some vs always-ask
  defaults for actions and web access, per-connector/website/space/
  scheduled-task/protocol controls, import/export your information,
  retention settings and selective reset. Anonymous usage sharing is
  off by default; your data stays on this computer.
- 🧭 **Connectors catalog & Browser agent** — search Available/Connected
  connectors (Gmail, Calendar, Drive, Instagram, WhatsApp Business,
  Shopify, Stripe and more) with official OAuth/API-key connect flows,
  and a browser task page with step log, pause/takeover and approval
  before sign-in, submit, download, upload or payment. Engine picker:
  built-in fetch, optional user-installed Lightpanda (AGPL, separate
  process — never bundled; CDP serve on 127.0.0.1, fetch dump
  html/markdown/structured_data/png/pdf, MCP goto/tree/click/fill/
  extract with isolated sessions, robots.txt obeyed by default,
  telemetry disabled, record/replay scripts, local benchmark or a
  labelled vendor claim; Windows via WSL2/Docker), or your Chrome/
  Edge already running with --remote-debugging-port (CDP).

- 💻 **Coding Agent** — open a project folder and give a task in plain
  words. A specialized pipeline (Context finder → Planner →
  Implementer → Reviewer → Tester) runs on your hub aliases or local
  model and returns a diff you accept or reject file by file, with
  per-turn undo. Commands, tests and commits need your approval tick.
  Coding guidelines (think before coding, simplicity first, surgical
  changes, goal-driven execution) are injected by default — toggle in
  the Coding Agent page; also on by default for Engineering AI
  Employees and available as the `coding-guidelines` skill in
  localbotz-skills. Project instructions generator creates/appends
  AGENTS.md / CLAUDE.md / .cursor/rules with detected language and
  test command, preview diff + approval, existing content preserved.
  A diff checker warns on unrelated files, large diffs and
  unrequested dead-code removal.
  Run 2–4 agents in parallel git worktrees, compare their diffs and
  merge the best one.
- 🛠️ **App Builder** — describe a website or app and get real project
  files (static HTML/CSS/JS or a React template) with live preview,
  edit-by-chat with the same diff approval, zip export, and honest
  deploy guides for your own GitHub Pages, Netlify, Vercel or VPS —
  LocalBotz does not host anything for you.
- ⌨️ **LocalBotz CLI & agent SDK** — the `localbotz` command
  (`cli/`) talks to your Hub from any terminal: `chat`, `code`
  (proposal first, `--apply` writes with backups), `models`, `usage`.
  Define custom agents as JSON (name, model, tools, prompt) and run
  them via the app API or MCP — see `docs/agent-sdk.md`.

- 🎭 **Privacy masking** — secrets and PII (API keys, tokens, private
  keys, emails, payment cards and IBANs with checksum validation,
  your own custom words/patterns) are masked in prompts before they
  reach a provider and restored in the reply, including streaming and
  tool arguments. Per-kind Mask / Warn / Block, a never-mask list, a
  Try-it tester, and a log that records kind and length only — never
  values. If masking is on and fails, the request is refused rather
  than sent unmasked.
- 🧭 **Routing groups & profiles** — named groups of provider/models
  with smart, round-robin, cheapest or fastest routing and failover;
  assign a group to an alias or call it as `group:<id>`. Save whole
  setups as profiles (Budget / Focus / Quality or your own) and switch
  every agent with one click.
- 🔌 **More provider presets** — DeepSeek, Kimi/Moonshot, GLM/Zhipu,
  MiniMax, Qwen/DashScope, Mistral, Groq, Together, Fireworks,
  SiliconFlow, NVIDIA NIM, xAI, Voyage, Ollama, LM Studio and any
  OpenAI- or Anthropic-compatible URL, each with its official base
  URL, key field and model-list fetch. Your official API keys only —
  no pooled subscriptions, no reading other tools' sign-in files.
- 🎛️ **Any model, any agent** — pick the model per connected coding
  agent (Pi, OpenCode, Codex and friends) from the Connections page;
  the config rewrite is atomic, preserves formatting/comments where
  feasible, backs up first and never touches auth fields.
- 📊 **Quota** — per-provider/key budget remaining and reset dates,
  plus usage and cost by model, agent and day.
- 🧩 **Plugins** — install tool/page plugins from a local folder or
  GitHub after a safety scan and your approval; enable/disable
  anytime, tools never auto-run.
- 🖍️ **Annotate (visual feedback)** — import or paste screenshots (or
  annotate a paused video frame with its timestamp), mark numbered
  points, boxes, circles, arrows, text and drag-to-move changes with
  recorded position/size deltas, group up to 64 pages into a project
  sheet with a pending/done/changed review loop, preview an editable
  plain-text change list, and send it to the Coding Agent as a
  structured task. Export/import feedback packages (JSON + images
  zip); MCP `feedback_list` / `feedback_get`. Annotations are stored
  separately — originals are never modified.
- 📣 **Outreach & Lead Generation** — Today / Outbound / Inbound /
  People & Companies / Calendar / Numbers / Set up. Find companies
  free via OpenStreetMap (category + city) or CSV import; paid
  sources show the estimated cost and ask before any run. Buying
  signals are read from the company's own website
  (robots-respecting, rate-limited, no model cost) and only used
  once you confirm them; decision makers are people named on
  company pages (max 2, source saved). Email status is verified /
  risky / guess / invalid and only verified addresses can send.
  Personal sequences draft into an approval Outbox — nothing sends
  without your approval (autopilot is opt-in with its own cap) —
  with pre-send checks, daily limit, office-hours window, pause
  kill switch, immediate opt-out suppression and a legal /
  deliverability guide.
- 🎨 **Marketing Studio** — Business DNA from a website scan
  (colors, fonts, tone, tagline, images, products) with a
  completeness score, guided from-scratch builder, doc/photo
  seeding and fictional sample templates. Campaigns turn a plain
  goal into 4–6 on-brand editable assets (Instagram/Facebook/
  LinkedIn, ad, YouTube thumbnail, email banner) with copy,
  hashtags/SEO, PNG/SVG download, Library save and posting
  reminders. Photoshoot variations via your own OpenAI/Gemini
  image key or honest local enhancement; photos → vertical promo
  video, highlight reels and looping animations; website and
  brand-book generators from the DNA.
- 👥 **AI Employees** — a team that runs on your hub provider
  APIs / local models (never consumer chat accounts). The
  **Create agent** dialog (Home, rail, Employees, Fleet) picks an
  avatar and name (random-name button) and where the agent runs:
  Auto (your online device, or the cloud sandbox), Cloud sandbox
  (temporary — files discarded), Cloud host (your VPS over SSH,
  persistent workspace, sleeps when idle, Pro and up), or an
  installed CLI agent such as Claude Code or Codex. Task routing
  honors the chosen device. Each
  employee (@handle, role, department) owns editable
  IDENTITY.md / SOUL.md / MEMORY.md + memory/ + skills/ files,
  30-snapshot backups and zip export. Assign tasks by name in
  plain words (codes like V-0012 by type), follow up in-thread,
  queue batches, and generate studio image/video briefs through
  your configured providers. Change model/provider and the
  employee — identity, memory, skills, history — moves with a
  summary carry-over. One-click marketing/sales/engineering/
  creative/research team templates. Other agents assign work via
  MCP (`employee_list`, `task_create`, `task_wait`, `task_reply`,
  `employee_set_model`), REST `/v1/employees` + `/v1/tasks`
  (OpenAPI at `/v1/openapi.json`) or the CLI (`localbotz assign
  @maya "…"`, `localbotz wait V-0012`, `localbotz employees`),
  gated by per-agent keys (read/generate/staff scopes), an audit
  log and a pause kill switch.

- ❤️ **Life Tracking & Analytics** — nutrition, water, habits,
  health, finance, sleep, workout and custom trackers with fields,
  units, daily goals and streaks, stored in local SQLite. Quick
  log by chat (“drank 500ml water”, “spent 200 on fuel”) or photo
  (vision estimates for macros/activity) — nothing saves until you
  confirm. Analytics with line/bar/area/pie charts, correlations
  (sleep vs workout, spending by category), AI insights and
  natural-language questions answered through a validated,
  parameterized query (never raw SQL from a model). CSV
  import/export, goal/reminder links, daily Feed card, MCP
  `track_log` / `track_query`. Health data stays on this
  computer; estimates are not medical advice.

- 🚀 **Fleet / Agent IDE** — bots/employees grid with live status,
  schedules & triggers (weekday/time, webhook, GitHub PR/check
  events), automations (nightly deps, weekly triage) and run
  history. Chat or terminal panes for installed CLI agents
  (Claude Code, Codex, OpenCode, Pi, Cline…), split layouts,
  orchestration (coordinator → workers in worktrees → merged
  review), diff line comments back to the agent, GitHub/Linear
  issue workspaces, draft commit/PR, Design Mode element picker,
  SSH hosts, mobile companion pairing (QR, approve from phone),
  dictation and Ctrl+K jump-anywhere.
- 🦸 **Super-Agents** — onboarding journey (Day 1 reads your
  selected sources, Week 1 first task), expertise scores from
  accepted/corrected work, lessons learned from corrections
  (review queue), speak-up/stay-quiet channel rules, morning
  brief, and proactive task proposals that wait for your
  approval. Own bots on Discord/Slack/Telegram/WhatsApp
  Business/LINE/Feishu with official tokens in the secret store.
  Pages co-written with agents (version history) and a Resource
  Library RAG with citations; team modes sequential/parallel/
  iterative/debate.
- 🏠 **Home** — simple rail (Home, Tasks and goals, Library,
  Marketplace, More for every page), your Agents list with
  suggested teammates to add in one click, and a plan-aware
  upgrade card. The center greets you by name and time of day,
  with Botz the mascot, a dismissible new-models bar (from your
  real provider lists; Try now switches the model), and one ask
  box: attach files, pick the execution environment
  (Auto-select device, this computer, your cloud sandbox VPS, or
  an SSH cloud machine from Fleet — unconfigured environments say
  so plainly instead of pretending), pick Auto or a model, send.
  Recent tasks and suggested prompts sit under the box; the
  office/activity dashboard follows below.
- 🪪 **Profile** — Settings > Profile: avatar photo or initial tile
  in your colour, fullname, username, interest chips that shape Home
  suggestions, Ideas, Feed topics and suggested agents, a local
  app-lock password (scrypt hash only), email, and connected
  Google/GitHub/Microsoft accounts via official OAuth with PKCE
  (identity only, tokens discarded; at least one sign-in method is
  always retained). Feeds the Home greeting, quotation contact
  email and Marketplace creator profile.
- 🏷️ **Labels** — Settings > Labels: Agent labels and Task labels
  tabs, filter by name, Personal/Team scope, name/colour/icon/
  description, usage counts, rename/delete. Assign labels to
  agents/employees/bots and to tasks/goals; filter and bulk-label
  from Fleet, AI Employees, Tasks and Goals.
- 🗂️ **Account menu & Workspaces** — account popover at the foot of
  the rail: profile tile, name and plan badge, real Agents / Topics /
  Messages counts and a trial-credits bar for the active workspace,
  workspace switcher, Settings, Upgrade plan, Get app and Sign out
  (app lock with your profile password). Personal plus team
  workspaces, each isolating its agents, tasks, library, memories
  and topics; create/rename/delete, switch instantly, invite members
  with owner/admin/member/viewer roles (shareable invite code), move
  content between workspaces, usage tracked per workspace.
- 🧰 **Built-in Tools** — 17 tools every agent can use: Memory,
  Web browsing, Skill store, Documents, Credentials, Works, Image
  generation, Video generation, Agent management, Cards,
  Calculator, Message, Goal, Task tools, Canvas, Planner and the
  LocalBotz Agent. Per agent: enable/disable, ask/allow/deny permission,
  test button and usage counts, with an approval queue for
  mutating actions. Sending messages and credential fills always
  ask; secret values are never shown to agents. Callable over MCP
  (`builtin_tools_list` / `builtin_tool_call`).
- 🧑‍🚀 **Agents catalog** — All / Verified / Public tabs, search,
  three Featured cards, and 13 categories (product, operations,
  engineering, content, marketing, design, learning, business,
  sales, finance/legal, people/HR, creator economy, personal
  life) with counts and a View-all page per category. 100+
  Webginet-verified ready agents; the + button adds one as an
  AI Employee with its full system prompt, skills preset and
  built-in tools preset. Public agents come from the
  Marketplace registry with their author and are validated
  (manifest, checksum, safety scan) before adding.
- 🛍️ **Marketplace** — Agents / MCP Servers / Skills tabs with
  ratings, activity and stability; install to workspace with
  manifest/checksum/safety validation (scripts never auto-run),
  publish your own agent/skill/MCP as an export package with a
  submit guide to the localbotz-skills repo, creator profile.
- 🧠 **Advanced Agent Memory** — episodic/semantic/procedural/
  working memory, hybrid retrieval (embeddings + BM25 + knowledge
  graph with neighbors traversal and score explanations),
  temporal validity with superseded facts and as-of search,
  consolidation (dedupe/merge/summarize/decay/conflict review),
  poisoning guard (source trust, integrity hash, per-agent/project
  isolation), optional Cognee/Mem0/Zep/Letta/Qdrant/Chroma/Neo4j
  connectors with your keys (local stays default), and a recall
  benchmark panel (hit rate/latency).

## Screenshots

Real screenshots land here as the Windows build is verified on hardware.
Until then, these are the screens in the app today:

| Screen | What it shows |
| --- | --- |
| **Your machine** | Hardware summary, loaded model, memory, model-fit advisor |
| **Models** | Your models + Explore, LocalBotz Picks, Hugging Face search |
| **Hub** | Providers, alias routes, failover, requests and cost |
| **Connections** | Coding agents detected, one-click connect |
| **Git Accounts** | Git identity profiles, one-click switch with backup/restore |
| **Team Chat** | 2–6 agents: parallel, review, relay, commander, broadcast compare |
| **Canvas** | Node workflows: prompt/model/tool/video, run + save JSON |
| **Notebook** | Local Markdown notes with search |
| **Spaces / Documents / Images / Videos / Podcasts** | Files & Media Library: collections, previews, players, podcast generation |
| **Memory** | Advanced Agent Memory: hybrid search, knowledge graph, consolidation, connectors, benchmark, review queue |
| **Skills** | Registry skills + design tools: install, enable, update, remove |
| **Add from link** | Paste a link → review plain-language draft → install |
| **Backup & Safety** | Encrypted backup export/import, emergency stop |
| **Office** | Goals, Meeting Board, meetings, tasks, sales, email, files |
| **Outreach** | Lead discovery, signals, approval outbox, replies, inbound, funnel |
| **Marketing Studio** | Business DNA, campaigns, photoshoot, promo video, brand book |
| **AI Employees** | Team on hub models, identity/memory/skills files, task codes, MCP/REST/CLI |
| **Life Tracking** | Trackers, chat/photo quick log, charts, correlations, Ask AI |
| **Fleet / Agent IDE** | Automations, terminal/chat panes, orchestration, design mode, pairing |
| **Super-Agents** | Onboarding, expertise, lessons, channels, Pages, RAG library |
| **Marketplace** | Agents/MCP/Skills catalog, install, publish, creator profile |
| **Quotations / Invoices** | Items, tax, convert quote → invoice, payments, export |
| **Reminders** | Quick add, repeat/snooze, auto-reminders, bell |
| **Drawings** | Canvas, CCTV symbols/templates, DXF/DWG, export |
| **Excel / Word** | Edit .xlsx/.docx, templates, agent help |
| **Integrations** | CRMs, open tools, webhooks in/out, custom REST |
| **Feed / Ideas** | Daily briefing, RSS, idea cards that run into goals |
| **Connectors** | Available/Connected catalog, official connect flows |
| **Browser** | Browser tasks, approvals, downloads to Library |
| **Settings: Credentials / Permissions / Data** | Vault, ask/allow/deny, export/reset |
| **Usage** | Token heatmap, speed, time-to-first-token |
| **Sessions** | Chat with local or cloud models, tools and artifacts |

<!-- Screenshot placeholders: add PNGs under assets/screenshots/ and embed here.
     Do not use mock/fake screenshots. -->

## How it works

```mermaid
flowchart LR
    U[You & your team] --> LB[LocalBotz Desktop]
    LB --> HUB[Creator Hub engine<br/>routing · failover · keys · budgets]
    HUB --> ENG[LocalBotz Engine<br/>free local GGUF models]
    HUB --> EXT[Optional local servers<br/>Magnitude · Ollama · LM Studio]
    HUB --> CLD[Cloud APIs with your keys<br/>Gemini · Claude · OpenAI · OpenRouter]
    LB --> AGT[Coding agents via Connections<br/>Pi · OpenCode · Codex · Cline]
    AGT --> HUB
```

Simple work stays free on your PC. Hard work routes to the cloud only when
you choose an alias that allows it — and every request is logged with tokens,
speed and estimated cost.

## Models & hardware

LocalBotz rates every model for *your* machine before you download gigabytes:

- **8 GB GPU + 32 GB RAM** (e.g. GTX 1070 class): 4B–8B models run well;
  12B-class models work with RAM offload; 70B is too big.
- **No GPU:** small 1B–4B models on CPU/RAM, cloud aliases for heavy work.
- **Big GPU:** larger quants fully on GPU, fastest generation.

Explore searches Hugging Face GGUF models, finetunes and quants, and shows
size, downloads, fit verdict and the best quant for your hardware.

## Plans

|  | Free | Pro | Team |
| --- | --- | --- | --- |
| Devices | 1 | 2 | 10 |
| Hub keys | 2 | 10 | 50 |
| Local models (Engine) | ✅ | ✅ | ✅ |
| Cloud providers (your keys) | — | ✅ | ✅ |
| MCP + coding-agent Connections | — | ✅ | ✅ |
| Employee keys & budgets | — | — | ✅ |
| Bots / routines | 2 / 1 | 5+ / unlimited | Unlimited |

## FAQ

**What hardware do I need?**
Any modern Windows PC runs the app. Local model speed depends on GPU/RAM —
the Your machine screen tells you exactly what fits before you download.

**Which models can I run?**
Open GGUF models through LocalBotz Engine, plus Magnitude, Ollama or
LM Studio if you already use them, plus cloud models from Gemini, Claude,
OpenAI and OpenRouter with your own official API keys.

**Is my data private?**
Yes — local-first. Prompts and files stay on your PC. Cloud requests go
directly from your PC to the provider using your key. Activation sends only
account/device-hash/version information to the LocalBotz license server.

**Do I need an API key?**
No. Local models are free with no key. Cloud models need your own official
API key (free tiers exist, e.g. Gemini AI Studio). LocalBotz never pools or
shares other people's accounts.

**What does it cost to run?**
Local inference costs only electricity. Cloud usage is billed by your
provider; LocalBotz tracks estimated cost per key so budgets stay in control.

**Can my team share one setup?**
Yes — Team plan gives each employee/agent a separate key with role, budget
and model access, all routed through one Hub.

## Roadmap

- [x] Desktop app shell, activation, sessions, tools & artifacts
- [x] Creator Hub merge: routing, failover, keys, budgets, MCP, jobs
- [x] LocalBotz Engine, Your machine, Models, Connections, Usage
- [x] Windows installer pipeline (GitHub Actions)
- [ ] Code-signed installer + public Releases
- [ ] Video Kit (voiceover + render) and YouTube research
- [ ] macOS build
- [ ] Fine-tuned LocalBotz Model

## Contributing

Issues and pull requests are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).
Please read [SECURITY.md](SECURITY.md) before reporting vulnerabilities.
Developer details live in [docs/developer-guide.md](docs/developer-guide.md)
and [MERGE_NOTES.md](MERGE_NOTES.md).

Run the sidecar tests (the shipped sidecar is stdlib-only; these are
test-only dependencies, and the signing keypair the tests use is
generated ephemerally per run — see
`sidecar/tests/signing_key_fixture.py`):

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m pytest sidecar/tests -q
```

## 📒 Planner

Pages, blocks and databases in one offline notebook: sidebar tree,
favorites/recent, Ctrl+P search, trash (30 days), version history,
templates, slash-menu block editor with comments, backlinks and a
table of contents. Databases where every row is a page, with Table,
Board (drag by status), List, Gallery, Calendar, Timeline, Chart,
Form and Feed views; text/number/select/multi/status/date/checkbox/
url/email/phone/person/formula/relation/rollup/button properties,
filters, sorts, grouping and totals. Starter pages: Content plan,
Clients and This week. Import Markdown, HTML, CSV/TSV, Word, Notion
and Obsidian zips; export Markdown/HTML/PDF/CSV, a backup, or a
one-file portable notebook (`localbotz-planner.html`). Ctrl+J AI chat
proposes changes and asks Allow/Deny before applying anything.

## License

[MIT](LICENSE) © Webginet Enterprise Private Limited.
Open models and libraries keep their own licenses — see
[THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES) and the attribution shown in-app.

---

<p align="center">
  ⭐ If LocalBotz saves you money or time, a star helps other builders find it.<br>
  Built by the <strong>Webginet Team</strong> at <strong>Webginet Enterprise Private Limited</strong> · <a href="https://www.webginet.com">www.webginet.com</a> · <a href="https://localbotz.io">localbotz.io</a>
</p>
