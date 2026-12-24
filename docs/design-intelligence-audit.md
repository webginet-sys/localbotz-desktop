# Design Intelligence — existing system audit

Webginet Team. Audit of the LocalBotz codebase before the Design
Intelligence upgrade. Everything below was verified in source, not
assumed. This is an enhancement of the existing platform; nothing
was rebuilt or replaced.

## Verified baseline

- **Stack**: Tauri 2 + React 19 + TypeScript + Tailwind 4
  (`package.json`, `src/index.css`), Python sidecar
  (`sidecar/localbotz_sidecar.py`, ~7.7k lines, wired-prefix
  dispatch), Node hub (`hub/server.js`, official provider APIs and
  local models only).
- **Working tree**: local `main` with a large uncommitted tree
  (Creator Hub merge + Planner). All existing changes preserved;
  no commit, push or merge made for this work.
- **Browser**: `sidecar/browser_agent.py` (~1.4k lines) fetches and
  extracts pages with SSRF guards (public http(s) only, private/
  local refused), per-site visit permissions (allow/ask/deny),
  size caps and history. It has no click/type automation.
  `sidecar/lightpanda.py` is an optional, user-installed external
  engine (never bundled), untested against a real binary here.
  No Chromium/Chrome/Playwright binary exists in this build
  environment, so real screenshot capture is unavailable here and
  is reported as such, never faked.
- **Memory**: `sidecar/agent_memory.py` (~2.4k lines) — SQLite/FTS
  store with scopes, review queue, secret-pattern refusal
  (`detect_secret`), and episodic/semantic/procedural layers.
  Hub `/v1/embeddings` exists for agent-memory semantic search.
- **Tools**: `sidecar/builtin_tools.py` — 17 built-in tools with
  per-agent enable + ask/allow/deny permissions, approval records
  for mutating actions, MCP listing. Planner is tool 17.
- **Agents**: `sidecar/agents_catalog.py` — 110 verified agents in
  13 categories; 60 carry the Planner role (tool + skill preset +
  prompt section). Preset tool ids must resolve in the built-in
  tools registry; skill presets are generated as files when an
  agent is added.
- **Coding**: `sidecar/coding.py` (~1.9k lines) — five-stage
  pipeline proposing diffs for per-file accept (nothing written
  until accepted), approval-gated commands, git worktrees, App
  Builder (static/React templates, model or honest template).
- **Frontend**: no router library; tabbed view-state in
  `src/App.tsx` + `src/lib/nav.ts`. Design tokens are CSS custom
  properties in `src/index.css` (7 named themes × light/dark,
  high-contrast override, shared `.card`/`.btn-primary`/`.input`
  helpers). Per-feature API clients import `request()` from
  `src/lib/sidecar.ts` (Planner pattern). Annotate page, Marketing
  Studio and Skills Manager (SKILL.md/DESIGN.md import) already
  exist.

## Gaps found

1. No design memory: nothing stored layout/component/UX patterns,
   quality evaluations or approved/rejected design decisions.
2. Browser Agent extracts text, not design structure: no palette,
   typography, spacing, component, breakpoint or accessibility
   analysis; no comparison of reference sites.
3. No design research/strategy step before coding, and no design
   brief path into the Coding Agent / App Builder.
4. Tokens lived only as CSS variables — no typed token model, no
   contrast/spacing validation, no measurable quality rubric.
5. No visual evaluation loop feeding results back into memory.
6. No design role in the agents catalog; design agents had no
   design-specific tool.

## Duplicates / weaknesses noted

- Token values existed in `index.css` only; the new typed tokens
  mirror them instead of forking a second palette.
- `reset_lazy_stores()` did not drop the Planner store; the new
  Design store (and Planner) are now reset there too.
- Several pages hard-code colours instead of CSS variables; the
  new page uses variables/helpers so themes keep working.

## Files extended (exact)

- New: `sidecar/design_intelligence.py`,
  `sidecar/tests/test_design_intelligence.py`,
  `src/pages/DesignIntelligence.tsx`,
  `src/lib/designIntelligence.ts`, `src/lib/designTokens.ts`,
  `docs/design-intelligence.md`, this audit.
- Extended: `sidecar/builtin_tools.py` (tool 18),
  `sidecar/agents_catalog.py` (design role + 4 agents),
  `sidecar/localbotz_sidecar.py` (store + routes),
  `sidecar/coding.py` (design brief hook),
  `src/App.tsx`, `src/lib/nav.ts` (route), count text in
  `src/pages/Guide.tsx`, `src/pages/BuiltinTools.tsx`,
  `src/lib/builtinTools.ts`, and the two count assertions in
  existing tests.

## Regression safety plan

- New module is stdlib-only and additive; existing stores, APIs,
  auth, permissions and workflows are untouched except additive
  parameters (`design_brief=""` defaults keep old calls identical).
- Run the new test file, then the full sidecar suite, then
  `npm run build`. Report pre-existing failures separately.
- No commit/push/merge: the batch lands locally on top of the
  pending Planner work for the owner's push/exe decision.
