# LocalBotz CLI

Command-line access to the LocalBotz hub running on your own machine —
chat, code proposals, model aliases and usage from any terminal.

Built by the **Webginet Team** at Webginet Enterprise Private Limited
([www.webginet.com](https://www.webginet.com)). Original implementation,
zero dependencies, Node.js >= 18.

The CLI talks only to your local hub. The hub routes requests to the
providers and local models **you** configured in the LocalBotz app —
official provider APIs (with your own keys) and local models. The CLI
itself holds no provider keys and sends nothing anywhere except the hub
address you point it at.

## Install

From this folder (inside the LocalBotz repo):

```bash
cd cli
npm link          # makes `localbotz` available on your PATH
# or:
npm install -g .  # install globally from this folder
```

On Windows, run the same commands in PowerShell or Command Prompt.
Check it worked:

```bash
localbotz --version
localbotz --help
```

## Setup

1. Start the LocalBotz app (the hub listens on `http://127.0.0.1:18722`
   by default).
2. In the app, open the **Hub** page and create a **hub key** for the
   CLI. Give it a name like `cli`, pick the model aliases it may use,
   and set a budget if you want one.
3. Put the key in your environment — never hardcode it in scripts you
   share, and never commit it to git:

   ```powershell
   # PowerShell (current session)
   $env:LOCALBOTZ_HUB_KEY = "<your hub key>"
   ```

   ```bash
   # bash / zsh (current session)
   export LOCALBOTZ_HUB_KEY="<your hub key>"
   ```

### Environment variables

| Variable | Required | Default | Purpose |
| --- | --- | --- | --- |
| `LOCALBOTZ_HUB_KEY` | Yes | — | Hub key created in the LocalBotz app. Used for `chat`, `code`, `models`, `usage`. |
| `LOCALBOTZ_HUB_URL` | No | `http://127.0.0.1:18722` | Hub base URL. Override if the app shows a different hub address. |
| `LOCALBOTZ_HUB_TOKEN` | No | — | Hub admin session token. Only needed for full hub-wide analytics in `localbotz usage`; without it, `usage` shows your own key's usage. |

## Commands

### `localbotz chat "prompt" [--model hub-fast]`

Sends one prompt to the hub's OpenAI-compatible
`POST /v1/chat/completions` and prints the reply. Default model alias
is `hub-fast`.

```bash
localbotz chat "Explain this error in one paragraph: ECONNREFUSED"
localbotz chat "Write a haiku about local AI" --model hub-quality
cat notes.txt | localbotz chat "Summarize:"
echo "some text" | localbotz chat        # piped stdin becomes the prompt
```

Options: `--model <alias>`, `--system <text>`, `--temperature <0-2>`,
`--url <url>`.

### `localbotz code "task" [--dir .] [--model hub-quality] [--apply]`

Asks the hub for a code change in a project folder. The CLI sends the
task, a file tree of `--dir` (dependency/build/VCS folders skipped),
and the contents of a few small relevant text files — bounded, so a
large repo cannot blow up the prompt.

**Nothing is written to disk by default.** You get a summary of the
proposed changes. Re-run with `--apply` to write them:

```bash
localbotz code "Add input validation to the login form" --dir .
localbotz code "Add input validation to the login form" --dir . --apply
```

`--apply` is deliberately strict:

- Files are written only from a strict JSON reply of the form
  `{"summary": "...", "files": [{"path": "src/app.js", "content": "..."}]}`.
  A free-text reply is printed for you to use manually; nothing is
  guessed or partially applied.
- Every path must stay inside `--dir`. Absolute paths, `..` traversal,
  Windows drive/UNC paths, and symlink escapes are rejected, and **all**
  files are validated before any file is written.
- Existing files are backed up to `.localbotz-backup/<timestamp>/`
  inside the project before being overwritten, and the CLI prints the
  backup location so you can undo.
- At most 50 files per proposal, 512 KB per file.

Review every proposal (e.g. `git diff`) and run your tests before
committing. You are responsible for code you accept.

### `localbotz models [--json]`

Lists the model aliases your hub key may use (`GET /v1/models`) —
typically `hub-cheap`, `hub-fast`, `hub-quality`, depending on how the
hub is configured and what your key allows.

### `localbotz usage [--range today|all] [--json]`

- With only `LOCALBOTZ_HUB_KEY`: your key's own usage for the current
  month (`GET /v1/usage`) — requests, budget, tokens, estimated cost.
- With `LOCALBOTZ_HUB_TOKEN` (hub admin session token) also set:
  hub-wide analytics (`GET /api/admin/usage/analytics?range=today|all`).

Costs are estimates from the hub's price table; your provider bill is
the source of truth. Local models cost you electricity and time, not
per-token fees — and there is no ad-funded "free" tier hiding anywhere:
cloud usage is billed by your provider to your own account.

### Help and version

```bash
localbotz --help
localbotz <command> --help
localbotz --version
```

## Errors

- **"No hub key set"** — create a hub key in the app and set
  `LOCALBOTZ_HUB_KEY` (see Setup).
- **"Cannot reach the LocalBotz hub"** — the app/hub is not running, or
  `LOCALBOTZ_HUB_URL` points at the wrong address.
- **HTTP 401** — the hub key is wrong, disabled, or expired. Create a
  fresh key in the app; do not paste provider API keys into
  `LOCALBOTZ_HUB_KEY` — it expects a hub key.

## Development

```bash
node --test cli/test/   # from the repo root
npm test                # from this folder
```

Tests use `node:test` with a mocked hub — no live hub or keys needed.
Layout: `bin/localbotz.js` (thin entry point), `lib/args.js` (parsing
+ help), `lib/hub.js` (hub client), `lib/code.js` (project context,
proposal parsing, safe apply), `lib/cli.js` (command dispatch).

See also [`../docs/agent-sdk.md`](../docs/agent-sdk.md) for building
custom agents on LocalBotz.

---

© Webginet Enterprise Private Limited · [www.webginet.com](https://www.webginet.com)
