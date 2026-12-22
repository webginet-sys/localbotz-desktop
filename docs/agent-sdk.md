# LocalBotz Agent SDK

Build your own agents on LocalBotz: define an agent as a small JSON
document, save it through the LocalBotz API, run it from the app, the
CLI, your own scripts, or any MCP client — always against the models
**you** configured (official provider APIs with your own keys, and
local models on your machine).

Built by the **Webginet Team** at Webginet Enterprise Private Limited
([www.webginet.com](https://www.webginet.com)).

## How it fits together

LocalBotz runs two local services on your machine:

| Service | Default address | What it does |
| --- | --- | --- |
| LocalBotz sidecar | `http://127.0.0.1:18721` | Agent runtime: sessions, tools, custom agents, local engine. Auth: per-launch bearer token (`LOCALBOTZ_SIDECAR_TOKEN`). |
| LocalBotz hub | `http://127.0.0.1:18722` | OpenAI-compatible model gateway: aliases (`hub-cheap`, `hub-fast`, `hub-quality`), failover, hub keys with budgets, usage, MCP server. Auth: hub keys created in the app. |

A custom agent is a named bundle of **model + prompt + tools**. When it
runs, the sidecar drives the tool loop; every model call goes through
the hub alias the agent names, so routing, budgets, failover and usage
tracking apply exactly as they do for chat. Provider API keys never
leave the hub's encrypted store — agents and scripts only ever hold
hub keys.

There is no ad-funded "free" model tier: cloud calls are billed by
your provider to your own account, and local models run on your own
hardware. If an alias has no provider or local model behind it, calls
fail with a clear error instead of silently going somewhere else.

## Defining a custom agent

An agent is one JSON object:

```json
{
  "name": "Code Reviewer",
  "model": "hub-quality",
  "tools": ["read_file", "list_dir", "search_files"],
  "prompt": "You are a strict but fair code reviewer. Read the changed files, flag bugs, security issues and missing tests. Never edit files; report findings as a short list ordered by severity.",
  "temperature": 0.2
}
```

### Fields

| Field | Required | Meaning |
| --- | --- | --- |
| `name` | Yes | Display name; also how you refer to the agent when running it. Keep it unique per workspace. |
| `model` | Yes | A hub alias (`hub-cheap`, `hub-fast`, `hub-quality`) or a local model id available in the app. Aliases are recommended: you can re-point an alias in the Hub page without editing every agent. |
| `tools` | Yes | Tool names the agent may use (see [Tools](#tools)). An empty list `[]` makes a pure chat agent. Grant the smallest set that does the job. |
| `prompt` | Yes | The agent's system prompt: role, rules, output format. This is where behaviour lives — be specific about what it must never do. |
| `temperature` | No | Sampling temperature, `0`–`2`. Low (`0`–`0.3`) for code/review, higher for drafting. Omit to use the provider/model default. |

Unknown fields are ignored, so you can keep your own notes in the same
file (for example `"description": "..."` for your team).

### Examples

A read-only research agent on a fast alias:

```json
{
  "name": "Repo Scout",
  "model": "hub-fast",
  "tools": ["list_dir", "search_files", "read_file"],
  "prompt": "Explore the workspace and answer questions about how the code works. Cite file paths for every claim. You cannot modify anything.",
  "temperature": 0.1
}
```

A drafting agent with no tools at all:

```json
{
  "name": "Release Notes Writer",
  "model": "hub-fast",
  "tools": [],
  "prompt": "Turn the bullet points you are given into friendly release notes: one headline, then grouped bullets (New, Improved, Fixed). No marketing fluff, no invented features.",
  "temperature": 0.6
}
```

A coding agent that may write — note the guardrails in the prompt, and
that write/shell tools still pass through LocalBotz approvals (below):

```json
{
  "name": "Bug Fixer",
  "model": "hub-quality",
  "tools": ["read_file", "list_dir", "search_files", "write_file", "run_shell"],
  "prompt": "Fix the reported bug with the smallest correct change. First reproduce it, then edit, then run the relevant tests. Never delete files, never change unrelated code, and stop and explain if the fix needs a design decision.",
  "temperature": 0.2
}
```

## Running agents through the LocalBotz API

Custom agents are managed through the sidecar's coding-agent routes.
Requests go to the sidecar base URL with the per-launch bearer token:

```bash
export LOCALBOTZ_SIDECAR_URL="http://127.0.0.1:18721"
export LOCALBOTZ_SIDECAR_TOKEN="<token from the running LocalBotz app>"
```

The token is generated per launch and stays on your machine; treat it
like a password and never commit it.

### Save an agent

`POST /coding/agents/save` with the agent JSON as the body:

```bash
curl -s -X POST "$LOCALBOTZ_SIDECAR_URL/coding/agents/save" \
  -H "Authorization: Bearer $LOCALBOTZ_SIDECAR_TOKEN" \
  -H "Content-Type: application/json" \
  -d @code-reviewer.json
```

Saving with an existing `name` updates that agent. The response echoes
the stored agent (`{ "ok": true, "agent": { ... } }`).

### List agents

`GET /coding/agents/list`:

```bash
curl -s "$LOCALBOTZ_SIDECAR_URL/coding/agents/list" \
  -H "Authorization: Bearer $LOCALBOTZ_SIDECAR_TOKEN"
```

Returns `{ "ok": true, "agents": [ ... ] }` with each saved definition.

### Run an agent

`POST /coding/agents/run` with the agent name and the task:

```bash
curl -s -X POST "$LOCALBOTZ_SIDECAR_URL/coding/agents/run" \
  -H "Authorization: Bearer $LOCALBOTZ_SIDECAR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
        "name": "Code Reviewer",
        "task": "Review the changes in src/auth/ and list any security issues."
      }'
```

The response contains the agent's final output plus a record of the
tool calls it made, so your script can log or display exactly what
happened:

```json
{
  "ok": true,
  "agent": "Code Reviewer",
  "output": "1. [high] src/auth/session.js — token compared with == ...",
  "toolCalls": [
    { "tool": "list_dir", "status": "ok" },
    { "tool": "read_file", "status": "ok" }
  ]
}
```

Runs execute under the same permission mode as the app session that
owns the workspace (see [Safety and approvals](#safety-and-approvals)).
A run that needs an approval it cannot get fails with a clear error
rather than proceeding silently.

### Calling a model directly (no agent)

If you only need a completion, skip the agent layer and call the hub's
OpenAI-compatible API with a hub key — any OpenAI SDK works by pointing
its base URL at the hub:

```bash
curl -s http://127.0.0.1:18722/v1/chat/completions \
  -H "Authorization: Bearer $LOCALBOTZ_HUB_KEY" \
  -H "Content-Type: application/json" \
  -d '{
        "model": "hub-fast",
        "messages": [{ "role": "user", "content": "Hello from my script" }]
      }'
```

`GET /v1/models` lists the aliases your key may use; `GET /v1/usage`
shows your key's own usage. This is exactly what the LocalBotz CLI
uses (see [CLI](#cli-summary)).

## Agents over MCP

LocalBotz ships an MCP server (`hub/mcp-server.js`, stdio, JSON-RPC
2.0) so MCP clients — coding tools and other agents — can call your
hub. It authenticates with a hub key, never a provider key:

```bash
CREATOR_HUB_URL=http://127.0.0.1:18722 \
CREATOR_HUB_KEY="<hub key created in the app>" \
node hub/mcp-server.js
```

(Set `CREATOR_HUB_URL` as above when running inside LocalBotz; the
standalone hub default is port 8787. The `youtube_*`, `memory_*` and
`skills_*` tools additionally need `LOCALBOTZ_SIDECAR_URL` /
`LOCALBOTZ_SIDECAR_TOKEN`. MCP availability follows your LocalBotz
plan.)

Tools the MCP server exposes today:

| Tool | Purpose |
| --- | --- |
| `hub_chat` | Chat completion through a hub alias |
| `hub_models` | List aliases available to the key |
| `hub_usage` | The key's own usage |
| `hub_health` | Hub health/status |
| `hub_submit_job` / `hub_job_status` | Submit a background job and poll it |
| `youtube_outliers`, `youtube_titles`, `youtube_competitors`, `youtube_trends`, `youtube_transcript` | YouTube research via the sidecar |
| `memory_search`, `memory_add`, `memory_list`, `memory_forget` | LocalBotz memory |
| `skills_list`, `skills_get` | Installed skills |

**How a custom agent is exposed over MCP:** a saved agent is not
automatically a separate MCP tool. You reach the same capability two
ways from an MCP client:

1. **Prompt-shaped call** — call `hub_chat` with the agent's `model`
   alias and its `prompt` as the system message, plus your task. This
   reproduces a no-tools agent exactly, and a tools agent's reasoning
   (the MCP client supplies its own tools).
2. **Background job** — call `hub_submit_job` for longer work and poll
   with `hub_job_status`, so the client is not blocked while the hub
   works through alias failover.

For the full tool loop inside your LocalBotz workspace (file tools,
approvals, audit log), run the agent through
`POST /coding/agents/run` as above — that is the path where LocalBotz
enforces your permission settings.

## Tools

Agent `tools` entries name LocalBotz agent tools. The core set:

| Tool | What it does | Risk |
| --- | --- | --- |
| `list_dir` | List a folder in the workspace | Read-only |
| `read_file` | Read a workspace file | Read-only |
| `search_files` | Search file contents in the workspace | Read-only |
| `create_artifact` | Produce a document/artifact output | Low |
| `write_file` | Create or overwrite a workspace file | **Approval-gated** |
| `delete_file` | Delete a workspace file | **Approval-gated** |
| `run_shell` | Run a shell command | **Approval-gated** |

Guidance:

- **Start read-only.** Reviewers, scouts and summarizers never need
  write tools. Add `write_file`/`run_shell` only when the agent's job
  is to change things, and say so in its prompt.
- **Tools are workspace-scoped.** File tools resolve inside the
  session workspace; paths that escape it (including via symlinks) are
  refused. Credential stores and app data are never readable through
  tools.
- **Tool groups can be switched off** in the app (file operations,
  terminal, browser, web, connectors/MCP, messaging, routines,
  delegation, skills, documents, devices). An agent naming a tool from
  a disabled group simply cannot use it until you enable the group.
- **Name tools exactly.** Unknown names are rejected at save/run time
  with an error listing what was wrong, rather than being silently
  dropped.

## Safety and approvals

- **Approvals are not optional.** High-risk tools (`write_file`,
  `delete_file`, `run_shell`, and desktop/MCP actions) require a fresh
  user approval in the app unless you have explicitly set an
  "always allow" rule for that tool and scope. An agent definition
  cannot grant itself permission — `tools` is a request, your app
  settings decide.
- **Budgets apply.** Every run spends against the hub key/alias
  routing behind its `model`. Set per-key request/cost budgets in the
  Hub page for agents you run unattended; a run that would exceed its
  budget stops with a clear error.
- **Keys stay local and separated.** Provider keys live encrypted in
  the hub; agents, scripts and MCP clients hold only hub keys, which
  you can disable or rotate in the app without touching provider
  accounts. Never hardcode hub keys or the sidecar token in code you
  share.
- **Audit trail.** Tool calls are logged per session, and hub usage is
  recorded per key, so you can see what an agent did and what it cost.
- **You own the output.** Model-written code and text can be wrong.
  Review diffs, run tests, and keep backups/version control — the CLI's
  `code --apply` backs up overwritten files for the same reason.

## CLI summary

The LocalBotz CLI (`cli/`, see `cli/README.md`) is the quickest way to
use the hub from a terminal — and a working reference implementation
for the hub API:

```bash
cd cli && npm link                 # install the `localbotz` command
export LOCALBOTZ_HUB_KEY="<hub key created in the app>"

localbotz chat "Summarize this:" < notes.txt
localbotz code "Add validation to the login form" --dir .        # proposal only
localbotz code "Add validation to the login form" --dir . --apply
localbotz models
localbotz usage
```

`LOCALBOTZ_HUB_URL` defaults to `http://127.0.0.1:18722`.
`localbotz code` writes nothing without `--apply`, and `--apply` only
accepts a strict JSON file proposal with paths confined to `--dir`
(backups in `.localbotz-backup/`).

---

© Webginet Enterprise Private Limited ·
[www.webginet.com](https://www.webginet.com) · LocalBotz by the
Webginet Team.
