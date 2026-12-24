/** Built-in system guide — how LocalBotz is put together and the
 * rules for extending it safely. Original LocalBotz design by the
 * Webginet Team. */
export default function Guide() {
  const section = "card mt-4";
  const code = "rounded bg-gray-100 px-1 py-0.5 font-mono text-xs dark:bg-slate-800";
  const pre =
    "mt-2 overflow-x-auto rounded-md border border-gray-200 px-3 py-2 font-mono text-xs leading-relaxed dark:border-slate-700";

  return (
    <div className="mx-auto max-w-5xl px-6 py-8">
      <h1 className="page-title">System Guide</h1>
      <p className="page-sub">
        How LocalBotz works, and how to extend it safely — add a provider,
        a page or a pipeline without breaking keys, budgets or branding.
        Built by the Webginet Team · localbotz.io
      </p>

      <div className={section}>
        <h2 className="section-title">Architecture</h2>
        <p className="text-sm text-gray-500">
          Everything runs on this PC. The desktop shell starts two local
          services; the interface talks only to them, and they talk to
          providers through official APIs with keys you entered.
        </p>
        <pre className={pre}>{`┌──────────────────────────────────────────────────────────────┐
│ LocalBotz Desktop (Tauri shell + React interface)            │
│  Home · Bots · Sessions · Hub · Models · Connections         │
│  Video Kit · YouTube Research · Guide · Settings             │
└───────────────┬──────────────────────────┬───────────────────┘
                │ local token              │ local token
        ┌───────▼────────┐         ┌───────▼─────────────────┐
        │ Python sidecar │         │ Creator Hub (Node)      │
        │ 127.0.0.1:18721│         │ 127.0.0.1:18722         │
        │ engine, models,│         │ providers, aliases,     │
        │ Video Kit,     │         │ failover, employee/     │
        │ YouTube,       │         │ agent keys, budgets,    │
        │ secrets, bots  │         │ usage, jobs, MCP        │
        └───────┬────────┘         └───────┬─────────────────┘
                │                          │
     local GGUF models          official provider APIs only
     (LocalBotz Engine,         (Gemini, Claude, OpenAI,
      Ollama, Magnitude)         OpenRouter, ElevenLabs…)
                │
     license check → Webginet VPS (activation + heartbeat only)`}</pre>
        <ul className="mt-3 list-disc space-y-1 pl-5 text-sm">
          <li><strong>Sidecar</strong> (<span className={code}>sidecar/</span>) — local engine and model downloads, sessions, bots, routines, Video Kit pipeline, YouTube research, and the secret store.</li>
          <li><strong>Creator Hub</strong> (<span className={code}>hub/</span>) — one local OpenAI-compatible API in front of every provider: aliases (<span className={code}>hub-cheap</span>, <span className={code}>hub-fast</span>, <span className={code}>hub-quality</span>), ordered failover routes, employee/agent keys with budgets, usage and cost, job queue, MCP server.</li>
          <li><strong>Interface</strong> (<span className={code}>src/</span>) — React pages and components; clients in <span className={code}>src/lib/hub.ts</span> and <span className={code}>src/lib/sidecar.ts</span>. The Hub page polls <span className={code}>GET /api/admin/live</span> every 5 seconds for the Live Map and Agents dashboard.</li>
          <li><strong>Licensing</strong> — one LocalBotz plan (Free / Pro / Team) drives both the app and hub limits; the hub never needs a second license.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Key rules (never break these)</h2>
        <ol className="list-decimal space-y-1.5 pl-5 text-sm">
          <li><strong>Official APIs only.</strong> Providers are reached through their documented APIs with the user's own API keys. Never pool consumer logins, share accounts, or route around provider limits — that risks bans, refunds and lost work.</li>
          <li><strong>Secrets stay secret.</strong> Keys are entered in the app only, stored in the secret store / encrypted hub vault, and never displayed back, logged, committed, or sent anywhere except the provider they belong to. The UI shows “key saved”, never the key.</li>
          <li><strong>Local first.</strong> Services bind to 127.0.0.1 by default. Network access is opt-in, needs its own key, and is off unless the user turns it on.</li>
          <li><strong>Budgets are enforced by the hub,</strong> not the UI. The interface explains limits; the hub rejects work that exceeds a key's budget, expiry or allowed aliases.</li>
          <li><strong>Original content.</strong> Video Kit and YouTube Research are for making your own videos. Research outliers and titles, then create original work — do not re-upload other creators' videos, and label AI-generated content honestly where platforms require it.</li>
          <li><strong>Tests before shipping.</strong> Every change runs the frontend build, hub tests and sidecar tests (below). A red test blocks the release.</li>
          <li><strong>Branding.</strong> LocalBotz by the Webginet Team (Webginet Enterprise Private Limited) · localbotz.io · www.webginet.com. Keep names, icons and copy consistent; no third-party product names as our own.</li>
        </ol>
      </div>

      <div className={section}>
        <h2 className="section-title">Add a provider safely</h2>
        <ol className="list-decimal space-y-1.5 pl-5 text-sm">
          <li>Confirm the provider offers an <strong>official API</strong> with per-user API keys and terms that allow this use. If it only offers a consumer login, stop — do not integrate it.</li>
          <li>Add the adapter in the hub (<span className={code}>hub/</span>) behind the existing provider interface: list models, chat/completions, health check, error mapping (rate limit → cooldown + failover).</li>
          <li>Store the key encrypted in the hub vault via the admin API. Never return it from any endpoint; expose only <span className={code}>hasApiKey</span>.</li>
          <li>Respect plan limits (cloud providers are Pro/Team) and per-key budgets/aliases — routing goes through aliases, never straight to a provider from the UI.</li>
          <li>Add hub tests for the adapter (success, auth failure, rate limit, failover) with a fake upstream — no real keys in tests.</li>
          <li>Surface it in the Hub page providers list and Live Map (health dot + request count come from <span className={code}>/api/admin/live</span> automatically).</li>
        </ol>
      </div>

      <div className={section}>
        <h2 className="section-title">Add a page safely</h2>
        <ol className="list-decimal space-y-1.5 pl-5 text-sm">
          <li>Create <span className={code}>src/pages/YourPage.tsx</span> using the shared styles (<span className={code}>card</span>, <span className={code}>btn-primary</span>, <span className={code}>btn-ghost</span>, <span className={code}>input</span>, <span className={code}>label</span>, <span className={code}>pill</span>) so themes keep working.</li>
          <li>Add its id to <span className={code}>ViewId</span> and <span className={code}>NAV_ITEMS</span> in <span className={code}>src/lib/nav.ts</span>, and route it in <span className={code}>src/App.tsx</span>. Keep Models and Connections prominent in the rail.</li>
          <li>Talk to backends only through <span className={code}>src/lib/hub.ts</span> / <span className={code}>src/lib/sidecar.ts</span> — add typed methods there instead of fetching inline.</li>
          <li>Handle loading, error and empty states; a page must stay useful when its service is down. Respect <span className={code}>readOnly</span> (disable writes when the license is not active).</li>
          <li>Render unknown JSON defensively (known fields as tables, pretty-JSON fallback) rather than assuming a shape.</li>
          <li>Run <span className={code}>npm run build</span> and fix every TypeScript error before calling it done.</li>
        </ol>
      </div>

      <div className={section}>
        <h2 className="section-title">Add a pipeline safely</h2>
        <ol className="list-decimal space-y-1.5 pl-5 text-sm">
          <li>Put the work in the sidecar (or hub job queue for provider work) behind a small JSON contract: create → run → status/progress/steps/output/error. The UI polls; it never blocks on a long job.</li>
          <li>Make every step idempotent and resumable where practical, and report progress honestly — a stalled job must show up in the stall watcher, not hang silently.</li>
          <li>Read media and files locally; write outputs to a clear folder and return the path. Never upload user files to a third party without an explicit, named choice.</li>
          <li>Voice/media providers follow the same rules as model providers: official API, user's own key in the secret store (e.g. <span className={code}>elevenlabs-api-key</span>, <span className={code}>youtube-api-key</span>), never shown back.</li>
          <li>Video exports target 1440p and −14 LUFS integrated loudness (true peak ≤ −1 dBTP) unless the user picks otherwise.</li>
          <li>Add sidecar tests with tiny fixtures (no network, no real keys) covering success, bad input and a provider failure.</li>
        </ol>
      </div>

      <div className={section}>
        <h2 className="section-title">Git Accounts</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li>Profiles (label, git name/email, optional GitHub username and SSH key) live in the app data folder (<span className={code}>git-profiles.json</span>); the sidecar module is <span className={code}>sidecar/git_accounts.py</span>.</li>
          <li>Switching previews the exact commands first, backs up the previous values, then runs <span className={code}>git config</span> (global or repository-local), pins <span className={code}>core.sshCommand</span> when a key is chosen, and runs <span className={code}>gh auth switch</span> when the GitHub CLI is installed. Restore puts the backed-up values back.</li>
          <li>Tokens stay in the GitHub CLI / OS credential manager and are never read or stored; private SSH keys are never opened — only key names and public fingerprints are shown. All commands run as argv arrays, never through a shell.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Agent Memory</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Memory</strong> is LocalBotz's own local-first memory system: a SQLite store in the app data folder (<span className={code}>memory/memory.db</span>) with full-text search. Memories have a scope (user, team, agent:&lt;name&gt;, project:&lt;name&gt;), a kind (fact, preference, decision, person, project, task, lesson), tags and confidence.</li>
          <li><strong>Recall</strong> injects the most relevant memories into agent/team system prompts before a run and shows which were used; toggle it globally in Memory settings or per agent in Team Chat. Pinned memories always ride along.</li>
          <li><strong>Auto-capture</strong> (opt-in) extracts candidate memories from finished Team Chat runs with hub-cheap into a Review queue — nothing is saved until you approve, edit or reject it. MCP <span className={code}>memory_add</span> uses the same queue; <span className={code}>memory_forget</span> needs your explicit approval.</li>
          <li><strong>Semantic search</strong> is optional: set an embedding model in Memory settings and vectors come from the hub <span className={code}>/v1/embeddings</span> route with your own provider key. Without it, search is local full-text and results say which method ranked them.</li>
          <li>Secrets are refused at save time — keys and passwords belong in the secret store. Memories export/import as JSON (deduped by content hash) and ride inside the encrypted backup.</li>
          <li><strong>Memory types:</strong> episodic (events, decisions, tasks), semantic (facts, people, projects, preferences), procedural (lessons/how-to) and working (short-lived scratch space for one session, auto-expires after its TTL). The type is picked from the kind unless you choose one.</li>
          <li><strong>Hybrid search</strong> combines embeddings, full-text BM25, keyword overlap and a knowledge-graph boost, then reranks by recency, pin, use-count and trust — every result shows its score breakdown. The <strong>Graph</strong> tab draws entities/relations extracted on save; click a node for its memories.</li>
          <li><strong>Temporal validity:</strong> Supersede saves a newer version of a fact and keeps the old one as history; the as-of date filter searches facts as they were valid then. Consolidation (dry-run first, nightly optional) dedupes, merges near-duplicates, proposes episodic summaries, archives stale unused memories and flags conflicts into Review.</li>
          <li><strong>Safety:</strong> memories carry a source trust level and an integrity hash verified on read — a tampered row is quarantined and never recalled. Agent/project contexts only ever see user + team + their own scope.</li>
          <li><strong>Connectors &amp; benchmark:</strong> optional Cognee / Mem0 / Zep / Letta / Qdrant / Chroma / Neo4j mirrors (your keys, secret store, self-hosted URLs welcome; pulls land in Review) — local stays the default. The Benchmark tab measures recall hit rate@k and latency on a seeded sample set.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Skills &amp; design tools</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li>The <strong>Skills</strong> page installs skill packs and design tools from the <span className={code}>localbotz-skills</span> registry repository on GitHub (or a local folder with a <span className={code}>registry.json</span>) into the app data skills folder. Each entry is a folder with a <span className={code}>SKILL.md</span> / <span className={code}>DESIGN.md</span> (name, description, version, author frontmatter) plus optional templates and scripts.</li>
          <li>Installs verify the registry SHA-256 checksum, reject path traversal and oversized folders, and only copy allowlisted file types. Registry sources are GitHub https URLs or a local folder — nothing else is fetched.</li>
          <li>Scripts shipped with a skill are stored, never auto-run; running one asks for your approval and executes without a shell. Enable/disable, update and remove from the same page.</li>
          <li>Agents use enabled skills when selected in Team Chat (instructions join the system prompt) or over MCP with <span className={code}>skills_list</span> / <span className={code}>skills_get</span>.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Add from link</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li>Paste a YouTube, Facebook, GitHub or website link (or upload a file/zip): LocalBotz reads the transcript, README or page text, then drafts the skill or MCP tool in plain language — name, what it does, steps, tools, requirements, permissions, risks, source and licence.</li>
          <li>Facebook only exposes title/description, and some videos have no captions — then the wizard honestly asks you to paste the description or transcript instead of guessing.</li>
          <li>A safety scan flags dangerous commands, download-and-run, obfuscation and credential requests in plain words; blocked drafts cannot install until edited. MCP commands must be known runners (npx, uvx, python, node, docker).</li>
          <li>Skills install into the skills folder and switch on. MCP tools install switched off: test the connection to list tools, then enable/disable/remove. Env keys are entered by you into secret fields and stored in the secret store — never taken from the page.</li>
          <li>In Sessions or Team Chat, a message with a link plus "add this skill/MCP" shows a shortcut into the same wizard with the link prefilled.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Team Chat, Canvas, Notebook, Backup</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Team Chat</strong> runs 2–6 named agents (hub aliases or <span className={code}>engine:</span> local models) in parallel, review, relay or commander mode; <span className={code}>@name</span> mentions route a prompt to one agent. Broadcast compares answers side by side. Every run saves a local transcript with tokens/cost and exports Markdown. Agents only ever use official provider APIs with your keys, or local models — never pooled consumer accounts.</li>
          <li><strong>Canvas</strong> workflows are JSON graphs of prompt/model/tool/video/note/output nodes. Tool nodes run read-only tools freely; high-risk tools (shell, delete) need the node approval checkbox, and the emergency stop blocks them entirely.</li>
          <li><strong>Notebook</strong> notes are Markdown files in the app data folder with local search — nothing leaves the PC.</li>
          <li><strong>Backup</strong> exports a password-encrypted AES-256-GCM file (scrypt key derivation) with config, git profiles, transcripts, notes and workflows. Provider keys and secrets are scrubbed by default; including the encrypted vault is an explicit opt-in with a warning. Move the file over LAN/USB yourself — there is no cloud relay, and a QR code can only carry the filename/checksum, not the backup.</li>
          <li><strong>Emergency stop</strong> (Backup &amp; Safety page) halts active runs and blocks mutating tools and team/canvas runs until resumed. High-risk desktop tools always ask for approval, in every permission mode.</li>
          <li>Per-provider and per-agent-key budgets show remaining requests/cost and the monthly reset date on the Live Map and Agents dashboard; a provider over its monthly budget is skipped in failover.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Files &amp; Media Library</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li>The rail has a <strong>Files</strong> section (<strong>Spaces</strong>, <strong>Documents</strong>) and a <strong>Media</strong> section (<strong>Images</strong>, <strong>Videos</strong>, <strong>Podcasts</strong>). The older <strong>Library</strong> screen is unchanged — it is still where connectors, skills and tools live.</li>
          <li>A <strong>Space</strong> is a named collection for a project or topic. It can point at a folder on this PC and carry a memory scope, skill ids and agent names; its card counts documents, images, videos, podcasts, memories, skills and agents. <strong>Open space</strong> jumps to Documents filtered to that space.</li>
          <li>Documents, Images, Videos and Podcasts are one library filtered by kind: search, filter by space (All / Unassigned / a space), rename, edit the description, move an item between spaces, copy its path on this PC, or delete it. Items stored by LocalBotz say so; items linked from disk keep their original file untouched when removed.</li>
          <li>Add a file by picking it (up to 30 MB) or by pasting its full path — the path route has no size limit because the sidecar reads the file straight from disk. Documents preview as Markdown/text, images show as a thumbnail grid, and videos and podcast episodes play in the app. File bytes are fetched from the sidecar with its local token and shown through short-lived blob URLs; nothing is uploaded.</li>
          <li><strong>Podcasts → Generate from script</strong> turns a script into an episode with your own ElevenLabs or ai33 voice through the provider's official API. Save the key once in Video Kit — the same secret-store key is reused here and is never shown back.</li>
          <li>The client is <span className={code}>src/lib/fileLibrary.ts</span> (typed calls over <span className={code}>src/lib/sidecar.ts</span>); pages are <span className={code}>src/pages/Spaces.tsx</span> and the shared <span className={code}>src/pages/LibraryItems.tsx</span>. Writes respect <span className={code}>readOnly</span> when the license is not active; browsing, preview and playback keep working.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Office, Quotations, Invoices &amp; Reminders</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>3D Office</strong> shows your CRM inside a live 3D office: employee/agent avatars walk to the glass meeting room, call booths and desks based on real meetings, tasks and hub-key status. It is a visual simulation, not people tracking. Drag to orbit, scroll to zoom, click a person or desk for detail; Pipeline cards drag between deal stages and update the underlying quotation/sale; Contacts, Meetings, Team, Tasks and Reports reuse the same Office, Billing and Hub data. Day/night, pause and low-quality toggles help older GPUs, and the AI assistant asks for approval before any write.</li>
          <li>The <strong>Office</strong> section holds 3D Office, Dashboard, Goals, Meeting Board, Meetings, Tasks, Sales, Quotations, Invoices, Email, Reminders, Office Files and Company Profile. Goals track progress/owner/due date; meeting action items become tasks; sales entries feed reports, charts and CSV export.</li>
          <li><strong>Quotations</strong> are auto-numbered with items, discount and tax; an accepted quotation converts to an <strong>invoice</strong> in one click, with payments, balance and overdue status. Templates cover general, CCTV/security BOQ, IT services and video production. Exports are print-ready; PDF needs the optional reportlab package, otherwise the app says so and offers HTML print — never a fake PDF.</li>
          <li><strong>Email</strong> drafts and templates live locally; sending uses your own SMTP settings and inbox reading your own IMAP, with passwords in the secret store only. Nothing is sent without your click.</li>
          <li><strong>Reminders</strong> support natural-language quick add, repeat and snooze, plus auto-reminders for meetings, tasks, invoices, quotation expiry and goals. The bell in the title bar shows what is due.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Outreach &amp; Lead Generation</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Find companies</strong> free through OpenStreetMap (category + city, duplicates skipped), import a CSV, or quote a paid source — the estimated cost is shown and confirmed before anything runs, and placeholder adapters never charge you.</li>
          <li><strong>Research website</strong> reads the company&apos;s own public pages (robots.txt respected, rate-limited, no model cost) for buying signals — no online booking, hiring, ad pixel, outdated site — which you confirm or dismiss, plus decision makers named on those pages (max 2, source URL saved).</li>
          <li><strong>Email check:</strong> pattern suggestion from the company&apos;s known addresses, syntax + MX verification, role/disposable flags, and an optional Reoon/ZeroBounce key. Status is verified / risky / guess / invalid, and <strong>only verified addresses can send</strong>.</li>
          <li><strong>Outbox:</strong> personal sequences draft with your model or the built-in template. Nothing sends without your approval (autopilot is opt-in with its own daily cap). Pre-send checks block merge tags, banned phrases, shortened/too many links, long copy, suppressed or undeliverable addresses, the pause kill switch, the daily limit and sends outside office hours. Every email carries your identity, postal address and unsubscribe line; opt-outs suppress immediately and cancel pending steps.</li>
          <li><strong>Replies</strong> classify as interested / objection / auto-reply / opt-out, with answer drafts for approval and one-click meeting booking. <strong>Inbound</strong> leads arrive from your website form webhook. <strong>Numbers</strong> shows the found → verified → sent → reply → meeting funnel with CSV export, and <strong>Set up</strong> holds guardrails, the suppression list and the legal/deliverability guide (consent, CAN-SPAM/GDPR basics, separate sending domain, warmup).</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Marketing Studio</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Business DNA:</strong> scan a website (colors from its CSS, fonts, tone, tagline, images, products) into an editable profile with a completeness percentage, build one from scratch with guided palettes/values/aesthetic/fonts, seed it from uploaded docs/photos, or start from a fictional sample business.</li>
          <li><strong>Campaigns:</strong> a goal in plain words becomes a brief and 4–6 on-brand assets (Instagram/Facebook/LinkedIn posts, ad creative, YouTube thumbnail, email banner) with copy, hashtags and SEO keywords. Edit text and colors in place, download PNG/SVG, save to the Library, or schedule a posting reminder.</li>
          <li><strong>Photoshoot:</strong> AI variations with your own OpenAI/Gemini image key; without one, local studio-background enhancement — labelled honestly, never passed off as AI. <strong>Video:</strong> photos to a vertical multi-scene promo with brand text (your music file optional), highlight reels from raw footage, and looping animations from a still.</li>
          <li><strong>Website &amp; Brand Book</strong> generators build a landing page and a brand book (colors, typography, voice, do/don&apos;t) from the DNA; HTML always, PDF when reportlab is available.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">AI Employees</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Your team, your models:</strong> employees (@handle, role, department — Marketing/Sales/Engineering/Creative/Research/Ops or custom) run on hub provider APIs and local models, never consumer chat accounts. One-click templates create whole departments.</li>
          <li><strong>Files you own:</strong> every employee has editable IDENTITY.md, SOUL.md, MEMORY.md plus memory/ and skills/ folders, with 30-snapshot backups, restore and zip export.</li>
          <li><strong>Tasks by name:</strong> assign in plain words; codes carry the type (V-0012 video, M marketing, C code). Answers and files save with the task, follow-ups stay in-thread, and batches queue many prompts. Studio image/video uses your configured providers — no key means a plain message, never a fake asset.</li>
          <li><strong>Change model, keep the employee:</strong> identity, memory, skills and history move over with a summary carry-over note.</li>
          <li><strong>Agent access:</strong> MCP tools (employee_list, task_create, task_wait, task_reply, employee_set_model), REST /v1/employees + /v1/tasks with OpenAPI, and CLI (localbotz assign @maya &quot;…&quot;, localbotz wait V-0012, localbotz employees) — all gated by per-agent keys with read/generate/staff scopes, an audit log and a pause kill switch in Set up &amp; access.</li>
        </ul>
      </div>


      <div className={section}>
        <h2 className="section-title">Life Tracking &amp; Analytics</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Trackers</strong> for nutrition, water, habits, health, finance, sleep and workout — plus custom trackers with your own fields, units, daily goals and streaks. Everything is stored in a local SQLite file on this computer.</li>
          <li><strong>Quick log by chat:</strong> type “drank 500ml water” or “spent 200 on fuel”; the hub model (or the built-in parser offline) proposes an entry and <strong>nothing saves until you confirm</strong>. <strong>Photo log:</strong> upload a food or activity photo and a vision provider estimates calories/macros — always labelled an estimate, always confirm-first. Estimates are not medical advice.</li>
          <li><strong>Analytics:</strong> line/bar/area/pie charts over 7/30/90 days, totals and streaks, category breakdowns (spending by category), correlations such as sleep vs workout (correlation, not causation), and AI improvement suggestions.</li>
          <li><strong>Ask AI</strong> answers questions over your data through a validated, parameterized query — a model never runs raw SQL. Link a tracker to an Office goal or a daily reminder, see the daily summary on the Feed card, import/export CSV, or delete everything from Data &amp; Privacy. Agents use MCP <code>track_log</code> / <code>track_query</code> with the same confirm-first rule.</li>
        </ul>
      </div>


      <div className={section}>
        <h2 className="section-title">Fleet, Super-Agents &amp; Marketplace</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Fleet / Agent IDE:</strong> every bot and employee with live status, schedules and triggers (weekday/time, webhook, GitHub PR and failing-check events), automations such as nightly dependency updates and weekly triage, and full run history. Approval-required automations ping you instead of running.</li>
          <li><strong>Chat or Terminal:</strong> run installed CLI agents (Claude Code, Codex, OpenCode, Pi, Cline) in split panes beside browser and diff, move a conversation between chat and terminal, save layouts, dictate prompts, and jump anywhere with Ctrl+K. <strong>Orchestrate</strong> splits a big task across workers in git worktrees and merges results for your review; diff line comments go back to the agent, and GitHub/Linear issues can start their own workspace.</li>
          <li><strong>Design Mode</strong> picks an element in a browser preview and copies its HTML, styles and selector into agent chat. <strong>Run anywhere:</strong> SSH hosts with your key path (remote runs need approval) and a mobile companion — pair by QR/code, approve or reply from your phone. Pairing codes expire in 10 minutes.</li>
          <li><strong>Super-Agents:</strong> onboarding (Day 1 reads sources you select, Week 1 first task), expertise scores from accepted/corrected work, lessons from corrections through a review queue, speak-up/stay-quiet rules per channel, morning brief, and proactive proposals for unassigned tasks that wait for approval. Channel bots for Discord/Slack/Telegram/WhatsApp Business/LINE/Feishu use official tokens stored in the secret store, with webhook signature checks and reply-in-thread.</li>
          <li><strong>Pages &amp; Resource Library:</strong> long Markdown documents co-written with agents (edit proposals, version history, restore) and RAG answers over your documents/images/drafts with citations. Team modes: sequential, parallel, iterative and debate.</li>
          <li><strong>Agents:</strong> All / Verified / Public catalog with search, Featured cards and 13 categories. Tap + to add a ready agent as an AI Employee with its prompt, skills and tools preset. Public agents show their author and are validated before adding.</li>
          <li><strong>Marketplace:</strong> Agents / MCP Servers / Skills with ratings, activity and stability. Installs validate manifest, checksum and safety scan — scripts never auto-run. Publish your own as an export package with a submit guide to the localbotz-skills repo.</li>
          <li><strong>Account &amp; Workspaces:</strong> the account menu at the foot of the rail shows your profile, plan, real Agents/Topics/Messages counts and trial credits for the active workspace, and switches workspaces. Personal holds everything not moved elsewhere; team workspaces isolate their agents, tasks, library, memories and topics, with owner/admin/member/viewer invites and usage per workspace. Sign out locks the app with your profile password.</li>
          <li><strong>Built-in Tools:</strong> the 19 tools agents can call — Memory, Web browsing, Skill store, Documents, Credentials, Works, Image/Video generation, Agent management, Cards, Calculator, Message, Goal, Task tools, Canvas, Planner, Design Intelligence, Multi-Agent RAG and the LocalBotz Agent. Per agent you can switch each tool on/off and set Ask/Allow/Deny; Ask queues mutating actions for your approval, and sending messages or credential fills always ask. Each tool has a Test button and usage count, and agents reach them over MCP too.</li>
          <li><strong>Labels:</strong> Settings &gt; Labels has Agent labels and Task labels tabs with name filter and Personal/Team scope. Create labels with colour, icon and description, see usage counts, rename or delete. Assign them to agents/employees/bots and tasks/goals, then filter or bulk-label from Fleet, AI Employees, Tasks and Goals.</li>
          <li><strong>Advanced Memory:</strong> episodic/semantic/procedural/working types, hybrid search with score explanations, knowledge-graph view, temporal validity and as-of search, consolidation with conflict review, integrity/trust/isolation guards, optional external memory connectors with your keys, and a recall benchmark.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Drawings, AutoCAD, Excel &amp; Word</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Drawings</strong> is a canvas with layers, grid, dimensions and symbols — including CCTV cameras with view cones — plus floor-plan, office, CCTV, network and thumbnail templates. Export PNG, SVG or print; CCTV counts can add items to a quotation.</li>
          <li><strong>AutoCAD:</strong> DXF read/write is built in (lines, polylines, circles, arcs, text, layers, blocks) and opens in AutoCAD, LibreCAD and QCAD. DWG is a proprietary binary format: it converts only through an installed LibreDWG/ODA converter, and the app tells you plainly when none is installed.</li>
          <li><strong>Excel &amp; Word</strong> open, edit and save real .xlsx/.docx files: sheets, formulas and formatting; headings, lists and tables; templates for letters, proposals and minutes. Agent summarize/clean/draft help always waits for your approval, and saves keep a version backup.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Integrations, CRMs, Webhooks &amp; Connectors</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Integrations</strong> connect CRMs and open tools (HubSpot, Zoho, Odoo, ERPNext, Pipedrive, Nextcloud, WooCommerce, Slack, Telegram, WhatsApp Business and more) through official APIs with your own keys, stored in the secret store and never shown back. Contacts, deals and tasks sync with Office/Sales.</li>
          <li><strong>Webhooks out</strong> send signed events (quotation, invoice, task, sales, reminder) to n8n, Make, Zapier or any URL, with retries and a delivery log. <strong>Webhooks in</strong> accept a secret-token POST and create a lead, task, reminder or note — keep the token private and do not expose the local port to the internet without a tunnel you trust.</li>
          <li>The <strong>Connectors</strong> catalog (Available / Connected) covers Gmail, Calendar, Drive, Instagram, Shopify, Stripe and more. Connectors without a finished adapter show an honest setup guide instead of pretending to be connected.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Feed, Ideas &amp; Browser</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Feed</strong> is a local daily briefing built from your goals, tasks, meetings, sales and reminders, plus RSS feeds you add. Summaries are labelled by origin; offline it falls back to a plain list.</li>
          <li><strong>Ideas</strong> cards carry why, effort, impact and steps. <strong>Run idea</strong> creates the goal, tasks and board cards; save, dismiss or ask for more like it.</li>
          <li>The <strong>Browser</strong> agent runs website tasks with a step log, pause/takeover and approval before sign-in, submit, download, upload or payment. Downloads land in the Library.</li>
          <li><strong>Engine picker:</strong> built-in fetch (no JavaScript), optional <strong>Lightpanda</strong>, or your Chrome/Edge over CDP. Lightpanda is AGPL and is never bundled — you install it yourself (official releases; on Windows use WSL2 or Docker, there is no native Windows build) and LocalBotz runs it as a separate process with telemetry disabled and robots.txt obeyed by default. It adds a CDP server on 127.0.0.1, fetch dumps (html/markdown/structured_data/png/pdf), MCP agent steps (goto/tree/click/fill/extract) in isolated sessions, record/replay scripts and a benchmark that is measured locally or clearly labelled as a vendor claim.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Credentials, Permissions &amp; Data Controls</h2>
        <ul className="list-disc space-y-1.5 pl-5 text-sm">
          <li><strong>Secure Credentials Store</strong> (Settings) keeps site passwords and API keys in an encrypted vault, masked in the UI. Each credential is allow / ask every time / never for agent use; reveal needs re-auth and auto-hides; the audit log records events, never values.</li>
          <li><strong>Permissions</strong> (Settings) set ask-for-some vs always-ask defaults for actions and web access, with per-connector, website, space, scheduled-task and network-protocol controls. High-risk actions always ask.</li>
          <li><strong>Data Controls</strong> (Settings): import memory into the review queue, export your information (secrets excluded, encrypted option), retention settings, and selective reset with backup-first confirmation. Anonymous usage sharing is off by default and nothing is sent unless you turn it on.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Coding Agent, App Builder, CLI &amp; agent SDK</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
          <li><strong>Coding Agent</strong> (Create section): open a project folder, browse the file tree, edit with basic syntax highlighting, then describe a task. Five specialized subagents run in order — Context finder, Planner, Implementer, Reviewer, Tester — on your hub aliases (<code>hub-cheap</code>/<code>hub-fast</code>/<code>hub-quality</code>) or the local Engine model. Nothing is written until you accept the diff, file by file; every turn can be undone. Commands/tests and git commits need your explicit approval tick.</li>
          <li><strong>Coding guidelines</strong> (think before coding, simplicity first, surgical changes, goal-driven execution) are injected into Coding Agent prompts by default — toggle in the panel at the top of the page; Engineering AI Employees get them too, and the full text ships as the <code>coding-guidelines</code> skill. The <strong>project instructions generator</strong> creates/appends AGENTS.md, CLAUDE.md and .cursor/rules with your repo&apos;s language and test command detected, preview diff first, approval before writing, existing content preserved. The <strong>diff checker</strong> warns on unrelated file changes, large diffs and dead-code removal nobody asked for.</li>
          <li><strong>Parallel agents:</strong> create 2–4 git worktrees (one branch per agent), run a task in each, compare diffs side by side and merge the one you choose. Worktrees live next to your project in <code>.localbotz-worktrees/</code>; removing one keeps its branch.</li>
          <li><strong>App Builder:</strong> describe a website/app, pick static HTML/CSS/JS or the React template, and get real files with a live preview. Edit by chat with the same diff approval, export a zip, then deploy to your own GitHub Pages, Netlify, Vercel or VPS using the built-in guides — LocalBotz itself hosts nothing.</li>
          <li><strong>LocalBotz CLI:</strong> in a terminal, <code>localbotz chat</code>, <code>localbotz code</code> (proposal first; <code>--apply</code> writes with backups), <code>localbotz models</code> and <code>localbotz usage</code> talk to your Hub with your own hub key from the environment. Install from the <code>cli/</code> folder — see its README.</li>
          <li><strong>Custom agents (SDK):</strong> define an agent as JSON — name, model, tools, prompt — in the Coding Agent page or via the API (<code>/coding/agents/save</code>, <code>/coding/agents/list</code>, <code>/coding/agents/run</code>) and MCP. Full reference: <code>docs/agent-sdk.md</code>. Declared tools are guidance for the model; high-risk actions still need your approval.</li>
          <li>Models are your own official provider API keys or local models only — there is no ad-funded free tier and no pooled logins behind these features.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Privacy masking, routing groups, profiles, quota &amp; plugins</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
          <li><strong>Privacy masking</strong> (Settings → Privacy masking): when enabled, API keys, tokens, private keys, emails, payment cards and IBANs (checksum-checked) and your custom words/patterns are replaced with placeholders like <code>{"{{EMAIL_1}}"}</code> before the prompt reaches a provider, then restored in the reply — including streaming and tool arguments. Each kind can Mask, Warn or Block; the never-mask list exempts exact values; the log keeps kind/length/first characters only. If masking fails, the request is refused (fail-closed). Use the Try-it tester before turning it on.</li>
          <li><strong>Routing groups</strong> (Hub page): group provider/models with smart, round-robin, cheapest or fastest ordering and failover. Assign a group to <code>hub-cheap</code>/<code>hub-fast</code>/<code>hub-quality</code> or call it directly as <code>group:&lt;id&gt;</code>.</li>
          <li><strong>Profiles:</strong> Budget, Focus, Quality or your own saved alias/group setup — Apply switches every agent at once. Editing aliases manually clears the active profile.</li>
          <li><strong>Provider presets:</strong> DeepSeek, Kimi, GLM, MiniMax, Qwen, Mistral, Groq, Together, Fireworks, SiliconFlow, NVIDIA NIM, xAI, Voyage, Ollama, LM Studio and custom OpenAI/Anthropic-compatible URLs. Presets only fill the official base URL — you add your own API key, and Fetch models lists what your key can use.</li>
          <li><strong>Any model, any agent</strong> (Connections page): set each connected agent's model; the config change is atomic with a timestamped backup and never touches sign-in/token fields. LocalBotz never reads other tools' sign-in files or keychains, and never pools subscriptions.</li>
          <li><strong>Quota page:</strong> budget remaining/reset per provider and hub key, usage and cost by model, agent and day.</li>
          <li><strong>Plugins page:</strong> install from a local folder or GitHub URL — scan first, approve warnings, blocked content is refused. Plugins install disabled; tools run only when enabled and approved per call.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Annotate — visual feedback</h2>
        <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
          <li>Import or paste a screenshot (desktop capture is not built in — import/paste only), or pause a video and annotate the frame; the timestamp is saved with the page.</li>
          <li>Tools: point, box, circle, arrow, text and drag-to-move. Dragging records before/after position and size, so the delta ("move right 15%, widen by 10%") is part of the feedback. Annotations are numbered, commented and stored separately from the original image.</li>
          <li>Group up to 64 pages into a project sheet with group comments and a review loop: pending → done, or changed pages come back for re-review only.</li>
          <li>Generate the change list to preview exactly what the agent will be told (editable plain text with coordinates, deltas and timestamps), then Send to Coding Agent with your project folder — it becomes a normal coding turn with diff approval. Mark pages done when the fix lands.</li>
          <li>Export a feedback package (JSON + images zip) to share, import one back, or let agents read sheets over MCP with <code>feedback_list</code> / <code>feedback_get</code>.</li>
        </ul>
      </div>

      <div className={section}>
        <h2 className="section-title">Run the tests</h2>
        <pre className={pre}>{`npm run build        # TypeScript + frontend bundle (must be clean)
npm run test:hub     # Creator Hub: providers, aliases, keys, budgets
npm run test:sidecar # Python sidecar: engine, Video Kit, YouTube, secrets`}</pre>
        <p className="mt-2 text-sm text-gray-500">
          In development, start the pieces by hand: <span className={code}>npm run hub</span>,{" "}
          <span className={code}>npm run sidecar</span>, then <span className={code}>npm run dev</span>.
          In the installed app the shell starts both services automatically.
        </p>
      </div>

      <p className="mt-4 text-center text-xs text-gray-500">
        LocalBotz — by the Webginet Team · Webginet Enterprise Private
        Limited · localbotz.io
      </p>
    </div>
  );
}
