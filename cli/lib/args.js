/*
 * LocalBotz CLI — argument parsing and help text.
 * Original implementation by the Webginet Team (Webginet Enterprise
 * Private Limited, www.webginet.com). Zero dependencies, Node >= 18.
 */

export const VERSION = '0.1.0';
export const DEFAULT_HUB_URL = 'http://127.0.0.1:18722';
export const COMMANDS = ['chat', 'code', 'models', 'usage'];

export class UsageError extends Error {
  constructor(message) {
    super(message);
    this.name = 'UsageError';
  }
}

const VALUE_FLAGS = {
  '--model': 'model',
  '--dir': 'dir',
  '--system': 'system',
  '--url': 'url',
  '--range': 'range',
  '--temperature': 'temperature',
};

const BOOLEAN_FLAGS = {
  '--apply': 'apply',
  '--json': 'json',
};

export const MAIN_HELP = `LocalBotz CLI v${VERSION} — by the Webginet Team (www.webginet.com)

Talk to the LocalBotz hub running on your own machine. The hub routes
your prompt to the providers and local models you configured in the
LocalBotz app (official provider APIs and local models only).

Usage:
  localbotz <command> [options]

Commands:
  chat     Send one prompt and print the reply (stdin pipe supported)
  code     Ask for a code change in a folder; prints a proposal and
           writes nothing unless you pass --apply
  models   List the model aliases your hub key can use
  usage    Show your hub-key usage (admin analytics with an admin token)

Global options:
  -h, --help       Show this help (or: localbotz <command> --help)
  -v, --version    Show the CLI version

Environment:
  LOCALBOTZ_HUB_URL    Hub base URL (default ${DEFAULT_HUB_URL})
  LOCALBOTZ_HUB_KEY    Hub key created in the LocalBotz app (required
                       for chat, code, models and usage). Never
                       hardcode it in scripts you share.
  LOCALBOTZ_HUB_TOKEN  Optional hub admin session token; only needed
                       for full usage analytics in "localbotz usage".

Examples:
  localbotz chat "Explain this error in one paragraph"
  cat notes.txt | localbotz chat "Summarize:"
  localbotz code "Add input validation to the login form" --dir .
  localbotz models
  localbotz usage --range today
`;

export const COMMAND_HELP = {
  chat: `localbotz chat — send one prompt to the hub and print the reply

Usage:
  localbotz chat "your prompt" [--model hub-fast]
  echo "some text" | localbotz chat "Summarize this:"
  cat file.txt | localbotz chat          (piped stdin becomes the prompt)

Options:
  --model <alias>        Hub model alias (default: hub-fast).
                         Run "localbotz models" to see your aliases.
  --system <text>        Optional system prompt.
  --temperature <0-2>    Sampling temperature.
  --url <url>            Hub base URL (default: $LOCALBOTZ_HUB_URL or
                         ${DEFAULT_HUB_URL}).
  -h, --help             Show this help.

Requires LOCALBOTZ_HUB_KEY (a hub key created in the LocalBotz app).
`,
  code: `localbotz code — propose a code change for a folder

Usage:
  localbotz code "task description" [--dir .] [--model hub-quality]
  localbotz code "task description" --dir ./my-app --apply

The CLI sends the task, a file tree of --dir, and the contents of a
few small relevant text files to the hub, then prints the model's
proposed changes as a summary. NOTHING is written to disk by default.

With --apply, files are written only when the model reply contains a
strict JSON object of the form:
  {"summary": "...", "files": [{"path": "src/app.js", "content": "..."}]}
Every path must stay inside --dir (absolute paths and ".." traversal
are rejected, and all files are validated before any is written).
Existing files are copied to .localbotz-backup/<timestamp>/ first.

Options:
  --dir <path>           Project folder (default: current folder).
  --model <alias>        Hub model alias (default: hub-quality).
  --apply                Write the proposed files (see above).
  --url <url>            Hub base URL (default: $LOCALBOTZ_HUB_URL or
                         ${DEFAULT_HUB_URL}).
  -h, --help             Show this help.

Requires LOCALBOTZ_HUB_KEY (a hub key created in the LocalBotz app).
Review every proposal before applying it; you are responsible for
code you accept.
`,
  models: `localbotz models — list model aliases available to your hub key

Usage:
  localbotz models [--json]

Options:
  --json                 Print the raw /v1/models JSON response.
  --url <url>            Hub base URL (default: $LOCALBOTZ_HUB_URL or
                         ${DEFAULT_HUB_URL}).
  -h, --help             Show this help.

Requires LOCALBOTZ_HUB_KEY (a hub key created in the LocalBotz app).
`,
  usage: `localbotz usage — show hub usage

Usage:
  localbotz usage [--range today|all] [--json]

With only LOCALBOTZ_HUB_KEY this shows your own key's usage for the
current month (GET /v1/usage). Full hub-wide analytics
(GET /api/admin/usage/analytics) need an admin session token in
LOCALBOTZ_HUB_TOKEN; when that variable is set, --range applies.

Options:
  --range today|all      Analytics range (admin token only; default:
                         today).
  --json                 Print the raw JSON response.
  --url <url>            Hub base URL (default: $LOCALBOTZ_HUB_URL or
                         ${DEFAULT_HUB_URL}).
  -h, --help             Show this help.
`,
};

/**
 * Parse argv (without node/script). Returns
 * { command, positionals, options, help, version }.
 * Throws UsageError on anything unrecognized.
 */
export function parseArgs(argv) {
  const args = [...argv];
  const options = {};
  const positionals = [];

  if (args.length === 0) {
    return { command: null, positionals, options, help: true, version: false };
  }

  const first = args[0];
  if (first === '--help' || first === '-h' || first === 'help') {
    const topic = args[1];
    if (topic && COMMANDS.includes(topic)) {
      return { command: topic, positionals, options, help: true, version: false };
    }
    if (topic) throw new UsageError(`Unknown command "${topic}". Run "localbotz --help".`);
    return { command: null, positionals, options, help: true, version: false };
  }
  if (first === '--version' || first === '-v' || first === 'version') {
    return { command: null, positionals, options, help: false, version: true };
  }
  if (!COMMANDS.includes(first)) {
    throw new UsageError(
      `Unknown command "${first}". Expected one of: ${COMMANDS.join(', ')}. Run "localbotz --help".`,
    );
  }

  const command = first;
  let rest = args.slice(1);
  let literal = false; // after "--", everything is positional text
  for (let i = 0; i < rest.length; i += 1) {
    const arg = rest[i];
    if (!literal && arg === '--') {
      literal = true;
      continue;
    }
    if (!literal && (arg === '--help' || arg === '-h')) {
      return { command, positionals, options, help: true, version: false };
    }
    if (!literal && arg.startsWith('--')) {
      const eq = arg.indexOf('=');
      const flag = eq === -1 ? arg : arg.slice(0, eq);
      const inlineValue = eq === -1 ? undefined : arg.slice(eq + 1);
      if (flag in BOOLEAN_FLAGS) {
        if (inlineValue !== undefined) {
          throw new UsageError(`Option ${flag} does not take a value.`);
        }
        options[BOOLEAN_FLAGS[flag]] = true;
        continue;
      }
      if (flag in VALUE_FLAGS) {
        let value = inlineValue;
        if (value === undefined) {
          value = rest[i + 1];
          if (value === undefined || value.startsWith('--')) {
            throw new UsageError(`Option ${flag} needs a value.`);
          }
          i += 1;
        }
        options[VALUE_FLAGS[flag]] = value;
        continue;
      }
      throw new UsageError(
        `Unknown option "${flag}" for "localbotz ${command}". Run "localbotz ${command} --help".`,
      );
    }
    positionals.push(arg);
  }

  // Per-command validation, so errors are clear before any network call.
  if (command === 'chat' || command === 'code') {
    // Prompt/task may also arrive via stdin for chat; checked in cli.js.
    if (options.range !== undefined || options.json) {
      throw new UsageError(`--range/--json are not options for "localbotz ${command}".`);
    }
  }
  if (command === 'code' && positionals.length === 0) {
    throw new UsageError('localbotz code needs a task, e.g. localbotz code "Fix the failing test".');
  }
  if ((command === 'models' || command === 'usage') && positionals.length > 0) {
    throw new UsageError(
      `"localbotz ${command}" takes no arguments (got "${positionals.join(' ')}"). ` +
        `Run "localbotz ${command} --help".`,
    );
  }
  if (options.apply && command !== 'code') {
    throw new UsageError('--apply is only valid for "localbotz code".');
  }
  if (options.temperature !== undefined) {
    const t = Number(options.temperature);
    if (!Number.isFinite(t) || t < 0 || t > 2) {
      throw new UsageError('--temperature must be a number between 0 and 2.');
    }
    options.temperature = t;
  }
  if (options.range !== undefined && !['today', 'all'].includes(options.range)) {
    throw new UsageError('--range must be "today" or "all".');
  }

  return { command, positionals, options, help: false, version: false };
}
