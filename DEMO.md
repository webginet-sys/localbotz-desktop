# LocalBotz — product demo script

A five-minute walkthrough of the desktop application, the Creator Hub
routing service and the LocalBotz Engine.

## Setup

- Install LocalBotz from `LocalBotz-Setup.exe` and launch it. The hub
  and engine services start automatically.
- Development: `npm run hub`, `npm run sidecar` and `npm run dev`
  (see [MERGE_NOTES.md](MERGE_NOTES.md) for environment variables).

## 1. Activation

Sign in through the browser; the `localbotz://activate` deep link
returns to the app and the active plan (Free, Pro or Team) appears in
the rail. The Hub page reflects the same plan and seat limits — a
single license covers the whole product.

## 2. Your machine and a free local model

Open **Hub → Your machine** to see detected GPU, VRAM, RAM and disk,
with a fit rating for each catalog model (runs well, RAM offload, or
too big for the machine). Download a recommended model, load it, and
set it as the `hub-cheap` route. Per-model settings — thinking mode,
system prompt, temperature, output limit, and advanced sampling
options — are saved per model, with a reset to recommended defaults.

External local runtimes (Magnitude, Ollama, LM Studio) and cloud
providers can be added from the Hub dashboard; cloud access uses the
customer's own official API keys.

## 3. Chat through the hub

In **Sessions**, choose **Hub Cheap** in the model picker and ask a
coding or office question. The reply streams through the hub, and the
request, token counts and cost (zero for local models) appear in
Usage.

## 4. Failover

In the dashboard's Load Balancer, give `hub-cheap` two routes — for
example LocalBotz Engine first and a cloud provider second. Disable
the first provider and send another message: the hub fails over
automatically and the failover counter increments. One local API,
with no single provider limit able to block work.

## 5. Employee and agent keys (Team)

Under **Employees & Agents**, create a key with a role, monthly
budget and allowed aliases. Team members and coding agents use that
key against the OpenAI-compatible endpoint
(`http://127.0.0.1:18722/v1`) or the MCP server
(`hub/mcp-server.js`). Provider keys never leave the host machine.

## 6. Usage and cost

**Hub → Usage** shows the token-activity heatmap, streak, today/all
time totals, per-model filtering, input/cached/output tokens,
request counts, generation speed and time to first token.

## 7. Models and Connections

The **Models** page lists downloaded models (load/unload, fit bar,
estimated and measured tokens/second) and an Explore tab with
LocalBotz Picks ranked for the machine, Hugging Face search and
per-quant fit verdicts. **Connections** detects installed coding
tools (Pi, OpenCode, Codex, Claude Code and others) and connects
them to the hub with a preview of every config change and a backup
of the original file. **Settings → About** shows component versions
and checks GitHub Releases for updates.

## Summary

One application: bots, office workflows and routines on the desktop;
every provider behind one local API with load balancing, budgets and
usage tracking; a built-in engine for free local models; and
Free/Pro/Team licensing. Roadmap items are listed in
[MERGE_NOTES.md](MERGE_NOTES.md).
