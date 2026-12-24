# Design Intelligence

Webginet Team · Webginet Enterprise Private Limited

Design Intelligence turns LocalBotz into a self-learning frontend
design engineer: it studies reference websites, remembers reusable
design patterns, reasons about the right approach for each module,
hands a design brief to the Coding Agent, and learns from measured
evaluations of what was built.

**Browse → observe → understand → extract → remember → reason →
design → code → test → improve.**

## What it does

### Design memory (`sidecar/design_intelligence.py`)
A persistent SQLite store (`<data_dir>/design-intelligence/design.db`,
the same app-data pattern as Planner) holding design patterns with
full metadata: industry, module, page type, component type, visual
style, device, quality, confidence, implementation relevance,
source reference, date analyzed, status
(candidate/approved/rejected/failed/successful/superseded) and
project constraints. Categories cover visual intelligence (layout,
palette, typography, spacing, radius, shadow, hierarchy, imagery,
responsive behaviour), component intelligence (navigation, sidebar,
product/restaurant cards, search, filters, tables, widgets,
charts, forms, dialogs, notifications, checkout), UX intelligence
(journeys, checkout, search, information architecture,
accessibility, feedback, error recovery, loading/empty states) and
learning intelligence (successes, failures, approvals, rejections,
implementation results, quality evaluations).

- Duplicates merge by content fingerprint instead of piling up.
- A newer approved pattern supersedes older contradictory ones;
  history is kept.
- Low-quality patterns (below 0.35) are refused as
  candidate/approved and can only be recorded as rejected/failed
  learning.
- Secrets are refused with the same patterns Agent Memory uses.
- Search is ranked keyword retrieval with filters (module, page
  type, component, style, device, category, status, minimum
  quality); successful/approved patterns rank higher. The result
  names its method — no embeddings are claimed when none are
  configured.
- Ships with 28 original seed patterns (`source=localbotz-seed`)
  covering B2C e-commerce, B2B, marketplace, restaurant
  management, food delivery, catalog, orders, inventory, supply
  chain, vendor, customer, delivery, admin dashboard, analytics/BI
  and general design-system rules.

### Website design analysis
Analyze a public URL or pasted HTML/CSS: DOM summary, component
detection, colour palette, typography, spacing scale, radius,
shadows, breakpoints, layout signals (grid/flex), interactive
states (tabs, dropdowns, modals, hover, filters), loading/empty/
error signals, and accessibility signals (alt text, labels, ARIA,
focus styles, declared contrast pairs). Multiple analyzed sites
can be compared and ranked with reasons. Findings save as
*candidate* patterns — never auto-approved, and only as abstract
guidance: external sites are inspiration, never copied assets,
logos, text or protected designs.

Fetching reuses the Browser Agent's safeguards (public http(s)
only, private/local refused, per-site permissions) plus robots.txt
respect and per-host rate limiting. Login-walled pages are not
scraped.

**Honest limits:** responsive verdicts are inferred from
breakpoints/layout signals and labelled `inferred-from-css`.
Screenshots are captured only when a real Chromium/Chrome binary
is installed on the machine; otherwise the status says unavailable.
There is no vision-model step unless a provider is configured
through the normal official-API/local-model routes.

### Research, strategy and the approval gate
Given a request plus module and style (premium minimal, enterprise
dashboard, modern SaaS, marketplace, food delivery, editorial,
conversion e-commerce, data-dense admin), Design Intelligence
measures the current page's weaknesses, searches design memory,
optionally analyzes references, compares approaches, and produces
a structured strategy — selected patterns with reasons, tokens,
layout plan, component plan, accessibility plan, risks — plus a
markdown design brief the Coding Agent / App Builder consumes via
the `design_brief` parameter.

The autonomous workflow persists every run:
request → understand page → design system → memory search →
reference browse → extract → strategy → **approval gate** →
generate → run → screenshot/evaluate → refine → functional tests →
save learning → report. Major changes stop at the gate. Nothing
auto-deploys, nothing destructive runs, and the Coding Agent's
per-file accept flow still applies after approval.

### Design system tokens and measurable quality
Typed tokens (`src/lib/designTokens.ts`, mirrored in the sidecar)
cover colour (light + dark), typography, spacing, radius, shadow,
breakpoints, animation and accessibility rules, matching the CSS
variables in `src/index.css`. The validator computes WCAG contrast
ratios and spacing-scale consistency numerically. The quality
rubric scores contrast, accessibility, hierarchy, spacing
consistency, responsive coverage, state coverage and component
consistency — numbers with evidence, not vibes.

### Evaluation and self-improvement
Evaluating an implementation produces a defect list with severity
and a concrete fix per defect. Recording an outcome
(approved/rejected/failed/successful) adjusts the quality of the
patterns used and marks them successful/failed, so future searches
rank by proven results.

## How agents use it
- Built-in tool **Design Intelligence** (tool 18) with actions
  overview, search, analyze, strategy, evaluate, save_learning.
  Per-agent enable + ask/allow/deny like every built-in tool;
  writes ask first by default; agents cannot delete patterns.
  It is listed over MCP with the other built-in tools.
- 36 catalog agents carry the Design Intelligence role (design,
  frontend, UX, marketing, creator and product agents), including
  four new verified agents: Frontend Design Engineer, Design
  System Architect, Design Intelligence Researcher and Visual QA
  Reviewer. Catalog: 114 verified agents at introduction
  (117 after the Multi-Agent RAG specialists were added).
- The **Design Intelligence** page (Office rail) shows memory
  stats, website analysis, the pattern browser with
  approve/reject, the strategy builder with workflow approval,
  evaluations, and the token viewer.

## API
All routes sit behind the sidecar's normal bearer auth:
`/design-intelligence/overview`, `/search`, `/pattern`,
`/pattern/status`, `/analyze`, `/compare`, `/strategy`,
`/evaluate`, `/evaluations`, `/tokens`, `/workflow`, `/workflows`,
`/workflow/decide`, `/coding-brief`.

## Rules that do not change
Official provider APIs and local models only — no consumer-login
pooling, proxies, cookie import or quota sync. No secrets in
design memory. Existing business logic, APIs, authentication,
permissions and workflows are preserved; components are extended,
not duplicated.
