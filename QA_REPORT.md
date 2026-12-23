# LocalBotz QA Report — 2026-12-22 (full functionality audit)

Scope: frontend build, all test suites, live sidecar+hub API smoke of every
major area, nav/render code check. Windows sidecar-startup fix was owned by a
separate worker and not duplicated here. Not pushed.

## Summary counts

| Check | Result |
|---|---|
| Frontend `npm run build` | PASS (249 modules; only >500 kB chunk warning) |
| Sidecar tests (pytest, venv) | 853 passed, 6 failed, 4 skipped, 12 errors + 3 modules uncollectable (see below); 4 of 6 failures fixed in this audit |
| Hub tests | 119/119 + gateway 95/95 PASS |
| CLI tests | 31/31 PASS |
| Scripts tests | create-agent 6/6, home 9/9, office3d all PASS |
| API smoke (live sidecar+hub) | 210 probes: 206 pass, 0 fail, 4 skip (POST-only areas) |
| Nav/render | 62 views, 24 settings pages, 0 dead routes, 1 placeholder page |

Note: system python has no pytest; unittest fallback ran 405 tests
(377 pass, 1 CORS failure in the startup worker's area, 27 import errors).
Full run used a throwaway venv with pytest+PyJWT.

## Area results (API smoke, all 200 unless noted)

PASS: Home/dashboard, Agents catalog, Employees, Fleet, Super-Agents,
Marketplace, Skills/Import, Built-in Tools, Office (goals/tasks/meetings/
sales/quotations/invoices/email/reminders), Library, Drawings/CAD,
Excel/Word templates, Integrations, Feed/Ideas, Credentials, Permissions,
Data Controls, Connectors, Browser, Coding Agent, Annotate (sheets),
Outreach, Marketing, Life Tracking, Memory, Models/Engine/machine,
Connections, Hub providers/models/usage, Profile, Service Models, Labels,
Workspaces, Video Kit, Team Chat transcripts, Canvas, Notebook,
Git Accounts status, 3D Office data (composed client-side, all sources 200).

Expected fresh-install non-200s (routes alive, correct behaviour):
- `GET /employees/backups?handle=qa-nonexistent` → 404 employee not found
- `GET /superagents/onboarding?handle=qa-nonexistent` → 400 unknown handle
- `GET /office/email/inbox` → 400 IMAP not set up
- `GET /vault/export-encrypted` → 423 unlock vault first
- `GET /license/status`, `/license/devices` → 401 no license token yet

Skipped (POST-only, no GET route; covered by unit tests): YouTube research,
Backup export/import, Annotate annotations, Git Accounts profiles CRUD,
Team Broadcast.

## Failures found

### Fixed in this audit (small bugs)
1. **Memory nightly consolidation ran more than once/day** (medium):
   `consolidate()` stamped `at` with wall-clock now, ignoring the scheduled
   moment, so the once-per-day guard compared the wrong date.
   Fixed in `sidecar/agent_memory.py` (pass `now`, stamp report with it).
2. **Marketing photo DNA colors empty without Pillow** (medium): packaged
   sidecar is stdlib-only, `_photo_colors` fell back to CSS color extraction
   on binary data → no colors. Added stdlib PNG dominant-color decoder
   (`_png_colors`) in `sidecar/marketing.py`.
3. **Agent run error masked by KeyError** (low): error handler used
   `run["resolved_model"]` before resolution, raising KeyError in the thread.
   Changed to `run.get("resolved_model")` in `sidecar/agent.py`.
4. **Stale tests** (low): skills registry count 13→14 (coding-guidelines
   added) in `test_skills_manager.py`; hub error wording assertion in
   `test_ollama.py`. Verified: the 4 fixed tests + marketing suite pass.

### Not fixed — environment/fixture gaps (not app bugs, but block full CI)
5. **Missing test signing key** (medium, test infra): `test_bots.py`,
   `test_messaging.py`, `test_bots_routines_api.py` read
   `~/workspace/.scratch/lb-test-signing-key.pem` at import — file absent, so
   3 modules never collect; 12 further errors + `test_notifications`
   license test + `test_sidecar` signature test fail for the same key /
   missing `cryptography` package. Fix: generate/commit a test-only keypair
   fixture in-repo and add `cryptography` to test requirements.
6. **pytest not in dev environment** (low): `npm run test:sidecar` fails
   out of the box (`No module named pytest`). Add requirements-dev / venv doc.

### Placeholder / partial (from nav check)
7. **Settings → Devices is placeholder-only** (medium): "Not available in
   this milestone", toggles are local state, nothing persisted
   (`src/pages/settings/Devices.tsx`).
8. Partial placeholders: Settings → Browser browsing-data section,
   Library ToolsTab unavailable groups, App Builder deploy guides message.
9. **No unknown-route fallback** (low): bad view/settings id renders blank;
   settings id is plain string; `localbotz-open-view` event cast unchecked.

### Known honest limits (by design, labelled in app)
Cloud host/sandbox need user VPS/SSH; CLI-agent tasks run in terminal pane;
image/video generation need provider keys; private GitHub skill import not
supported; DWG needs external converter; 17 connectors setup-guide only;
Public agents tab empty until community listings exist; unsigned installer
(SmartScreen). Windows sidecar startup failure on David's OMEN is the
separate worker's fix — API smoke here proves sidecar+hub logic itself is
healthy when started.

## Verdict
App functionality is broadly working: every major area's API responds,
62/62 views render, hub/CLI/scripts fully green, sidecar 853 passing.
Remaining risks are test-infra fixtures, the Devices placeholder, and the
Windows startup issue being fixed separately.

## Big-bug fix pass (follow-up, 2026-12-23)

All big items above plus placeholder audit findings fixed:
- Test signing key: ephemeral test-only Ed25519 fixture
  (`sidecar/tests/signing_key_fixture.py`), no committed secret, all
  referencing tests updated; `requirements-dev.txt` added. Live-gateway
  cases skip cleanly without the gateway.
- Agent thread crash on model-resolution failure (None model/content
  into add_message) fixed at both layers + regression tests.
- Bare `GET /fleet` alias now dispatched; wired dispatch parses
  PUT/PATCH/DELETE bodies (was POST-only).
- Dead/misleading settings: Browser engine+approval wired to real
  sidecar settings/permissions, browsing-data clear real, master
  toggle/home disabled+labelled; Language wired via marked
  global-instructions line; Translucent panels + Two rows of tabs
  implemented; Link previews/Devices/terminal shell disabled+labelled;
  Environment GitHub status real; auto-update copy = check-only and
  startup check gated on toggle; Outreach paid sources labelled
  placeholder upfront, purchase-style flow removed.
- Service-model overrides: Writing + Planning routed for real,
  unrouted tasks badged Not yet active; acceptance verify has a manual
  UI caller, auto-verify honestly labelled not yet. Router Strong
  disabled+labelled. RAM cap enforced at engine load, memory/idle
  settings apply live, hub limit labelled stored-only.
- Marketplace: user rating separated from illustrative sample rating
  (backend + UI "your rating (local)").
- Library tool groups: built-elsewhere groups link to real pages,
  planned stay planned; dead ApprovalCard component removed.
- Unknown view/settings fallback cards; open-view event validated.
- Windows sidecar startup (separate worker): CORS for
  http://tauri.localhost, free-port fallback, stderr to sidecar.log,
  shell.log, CI smoke test serving /health with CORS + bundle check.

Final verification: sidecar 944 passed, 3 skipped; hub 119/119 +
gateway 95/95; CLI 31/31; scripts 6+9+office3d pass; frontend build
pass; live smoke health/agents(104)/fleet/marketplace/tools/
service-models/workspaces 200 with Tauri CORS origin.
Remaining honest limits only: provider keys for cloud/image/video,
DWG converter, private-repo skill import, unsigned installer,
cloud host/sandbox need user VPS/SSH, Devices companion not built
(disabled+labelled), acceptance auto-verify not yet.
