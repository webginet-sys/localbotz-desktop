/*
 * LocalBotz CLI — command dispatch.
 * Original implementation by the Webginet Team (Webginet Enterprise
 * Private Limited, www.webginet.com). Zero dependencies, Node >= 18.
 *
 * run() is injectable (env, fetch, stdin, stdout/stderr) so the test
 * suite can exercise every command without a live hub.
 */

import fs from 'node:fs';
import path from 'node:path';

import {
  VERSION,
  MAIN_HELP,
  COMMAND_HELP,
  UsageError,
  parseArgs,
} from './args.js';
import { HubError, createHubClient, requireHubKey, resolveHubConfig } from './hub.js';
import {
  applyProposal,
  buildCodePrompt,
  collectContext,
  extractCodeProposal,
  summarizeProposal,
} from './code.js';

export { parseArgs, VERSION, MAIN_HELP, COMMAND_HELP };

const CODE_SYSTEM_PROMPT =
  'You are a careful senior software engineer working inside the ' +
  'user\'s local project. Make the smallest correct change for the ' +
  'task. Reply with a short summary, then one strict JSON code block ' +
  '{"summary": "...", "files": [{"path": "relative/path", ' +
  '"content": "complete new file content"}]}. Paths must be relative ' +
  'to the project root. Never invent files that are not needed.';

async function readStdin(stdin) {
  if (!stdin || stdin.isTTY) return '';
  let text = '';
  stdin.setEncoding?.('utf8');
  for await (const chunk of stdin) text += chunk;
  return text;
}

function formatModels(data) {
  const rows = Array.isArray(data?.data) ? data.data : [];
  if (rows.length === 0) {
    return 'No model aliases are available to this hub key yet. ' +
      'Add a provider and alias in the LocalBotz app (Hub page), then retry.';
  }
  const lines = ['Model aliases available to your hub key:', ''];
  for (const row of rows) {
    lines.push(`  ${row.id}${row.owned_by ? `  (via ${row.owned_by})` : ''}`);
  }
  lines.push('', 'Use one with: localbotz chat "..." --model <alias>');
  return lines.join('\n');
}

function formatKeyUsage(data) {
  const lines = [
    `Hub key: ${data.hubKey ?? '(unknown)'}`,
    `Month:   ${data.month ?? '(unknown)'}`,
    `Requests this month: ${data.requestsThisMonth ?? 0}` +
      (data.monthlyRequestBudget
        ? ` of ${data.monthlyRequestBudget} budgeted`
        : ' (no monthly request budget set)'),
    `Tokens this month:   ${data.tokensThisMonth ?? 0}`,
    `Estimated cost:      $${Number(data.estimatedCostThisMonthUsd ?? 0).toFixed(4)} ` +
      '(estimate only; your provider bill is the source of truth)',
  ];
  lines.push(
    '',
    'Tip: set LOCALBOTZ_HUB_TOKEN (hub admin token) for full hub-wide analytics.',
  );
  return lines.join('\n');
}

function formatAnalytics(data, range) {
  const t = data?.totals ?? {};
  const lines = [
    `Hub usage analytics (${range === 'today' ? 'today' : 'all time'}):`,
    `  Requests:        ${t.requests ?? 0} (${t.errors ?? 0} errors, ${t.failovers ?? 0} failovers)`,
    `  Input tokens:    ${t.inputTokens ?? 0}`,
    `  Output tokens:   ${t.outputTokens ?? 0}`,
    `  Cached tokens:   ${t.cachedTokens ?? 0}`,
    `  Total tokens:    ${t.totalTokens ?? 0}`,
    `  Estimated cost:  $${Number(t.estimatedCostUsd ?? 0).toFixed(4)} ` +
      '(estimate only; your provider bill is the source of truth)',
  ];
  if (Array.isArray(data?.models) && data.models.length > 0) {
    lines.push(`  Models seen:     ${data.models.join(', ')}`);
  }
  return lines.join('\n');
}


async function employeeApi(env, fetchImpl, urlOverride, path, { method = 'GET', body } = {}) {
  const base = (urlOverride || env.LOCALBOTZ_SIDECAR_URL || 'http://127.0.0.1:18721').replace(/\/$/, '');
  const key = env.LOCALBOTZ_AGENT_KEY;
  if (!key) {
    throw new UsageError(
      'LOCALBOTZ_AGENT_KEY is not set. Create a per-agent key in ' +
      'LocalBotz → AI Employees → Set up (read/generate/staff scopes) ' +
      'and set it in your environment. Never hardcode it in shared scripts.');
  }
  let response;
  try {
    response = await fetchImpl(base + path, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-LocalBotz-Agent-Key': key },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    throw new Error(`LocalBotz sidecar not reachable at ${base} (${err.message}). Start LocalBotz first.`);
  }
  const text = await response.text();
  let data = null;
  try { data = JSON.parse(text); } catch { /* raw */ }
  if (!response.ok) {
    throw new Error((data && data.error) || text.slice(0, 300) || `HTTP ${response.status}`);
  }
  return data;
}

function formatTask(task) {
  const lines = [`${task.code} @${task.employee} [${task.status}] ${task.title}`];
  if (task.answer) lines.push('', task.answer);
  if (task.error) lines.push('', `Error: ${task.error}`);
  for (const file of task.files || []) lines.push(`File: ${file.path}`);
  return lines.join('\n');
}

/**
 * Run the CLI. Returns an exit code (0 success, 1 error, 2 usage).
 */
export async function run(argv, io = {}) {
  const env = io.env ?? process.env;
  const stdout = io.stdout ?? ((text) => process.stdout.write(`${text}\n`));
  const stderr = io.stderr ?? ((text) => process.stderr.write(`${text}\n`));
  const stdin = io.stdin ?? process.stdin;
  const fetchImpl = io.fetchImpl ?? fetch;
  const cwd = io.cwd ?? process.cwd();

  let parsed;
  try {
    parsed = parseArgs(argv);
  } catch (err) {
    if (err instanceof UsageError) {
      stderr(`Error: ${err.message}`);
      return 2;
    }
    throw err;
  }

  if (parsed.version) {
    stdout(`localbotz ${VERSION}`);
    return 0;
  }
  if (parsed.help || !parsed.command) {
    stdout(parsed.command ? COMMAND_HELP[parsed.command] : MAIN_HELP);
    return 0;
  }

  const { command, positionals, options } = parsed;
  const config = resolveHubConfig({ env, urlOverride: options.url });
  const client = createHubClient({ ...config, fetchImpl });

  try {
    if (command === 'chat') {
      requireHubKey(config);
      const piped = (await readStdin(stdin)).trim();
      const promptText = positionals.join(' ').trim();
      let userContent;
      if (promptText && piped) userContent = `${promptText}\n\n${piped}`;
      else userContent = promptText || piped;
      if (!userContent) {
        stderr(
          'Error: localbotz chat needs a prompt, e.g. localbotz chat "Hello" ' +
            'or pipe text in: echo "hello" | localbotz chat',
        );
        return 2;
      }
      const messages = [];
      if (options.system) messages.push({ role: 'system', content: options.system });
      messages.push({ role: 'user', content: userContent });
      const { content } = await client.chat({
        model: options.model || 'hub-fast',
        messages,
        temperature: options.temperature,
      });
      stdout(content.trim());
      return 0;
    }

    if (command === 'code') {
      requireHubKey(config);
      const task = positionals.join(' ').trim();
      const dir = path.resolve(cwd, options.dir || '.');
      if (!fs.existsSync(dir) || !fs.statSync(dir).isDirectory()) {
        stderr(`Error: --dir is not an existing folder: ${dir}`);
        return 2;
      }
      const context = collectContext(dir, task);
      const { content } = await client.chat({
        model: options.model || 'hub-quality',
        messages: [
          { role: 'system', content: CODE_SYSTEM_PROMPT },
          { role: 'user', content: buildCodePrompt(task, context) },
        ],
        temperature: options.temperature,
      });

      let proposal;
      try {
        proposal = extractCodeProposal(content);
      } catch (err) {
        // Show the raw reply so the user still gets value, but never
        // guess-write files from an unstructured answer.
        stdout(content.trim());
        stderr(`\nNote: ${err.message}`);
        return options.apply ? 1 : 0;
      }

      stdout(summarizeProposal(dir, proposal));
      if (!options.apply) {
        stdout(
          '\nNothing was written. Review the proposal, then re-run with ' +
            '--apply to write these files (existing files are backed up ' +
            'to .localbotz-backup/ first).',
        );
        return 0;
      }
      const { written, backupDir } = applyProposal(dir, proposal);
      stdout(`\nApplied ${written.length} file(s):`);
      for (const rel of written) stdout(`  ${rel}`);
      if (backupDir) {
        stdout(`Backups of overwritten files: ${backupDir}`);
        stdout('To undo, copy the files back from that backup folder.');
      }
      stdout('Review the changes (e.g. git diff) and run your tests before committing.');
      return 0;
    }

    if (command === 'models') {
      requireHubKey(config);
      const data = await client.models();
      stdout(options.json ? JSON.stringify(data, null, 2) : formatModels(data));
      return 0;
    }

    if (command === 'usage') {
      const range = options.range || 'today';
      if (config.adminToken) {
        const data = await client.usageAnalytics(range);
        stdout(options.json ? JSON.stringify(data, null, 2) : formatAnalytics(data, range));
        return 0;
      }
      requireHubKey(config);
      const data = await client.keyUsage();
      stdout(options.json ? JSON.stringify(data, null, 2) : formatKeyUsage(data));
      return 0;
    }

    if (command === 'employees') {
      const data = await employeeApi(env, fetchImpl, options.url, '/v1/employees');
      if (options.json) { stdout(JSON.stringify(data, null, 2)); return 0; }
      const rows = data.employees || [];
      stdout(rows.length
        ? rows.map((e) => `@${e.handle}  ${e.name} — ${e.role} (${e.department}, ${e.model}, ${e.tasks_open} open)`).join('\n')
        : 'No AI Employees yet. Create one in LocalBotz → AI Employees.');
      return 0;
    }

    if (command === 'assign') {
      const [employee, ...rest] = positionals;
      const data = await employeeApi(env, fetchImpl, options.url, '/v1/tasks', {
        method: 'POST',
        body: { employee: employee.replace(/^@/, ''), prompt: rest.join(' '),
                type: options.type || 'general' },
      });
      stdout(options.json ? JSON.stringify(data, null, 2) : formatTask(data.task));
      return data.task.status === 'failed' ? 1 : 0;
    }

    if (command === 'wait') {
      const code = positionals[0].toUpperCase();
      const timeout = options.timeout ?? 120;
      const data = await employeeApi(
        env, fetchImpl, options.url, `/v1/tasks/${encodeURIComponent(code)}?wait=${timeout}`);
      stdout(options.json ? JSON.stringify(data, null, 2) : formatTask(data.task));
      return data.task.status === 'failed' ? 1 : 0;
    }

    stderr(`Error: unknown command "${command}". Run "localbotz --help".`);
    return 2;
  } catch (err) {
    if (err instanceof HubError || err instanceof UsageError) {
      stderr(`Error: ${err.message}`);
      return err instanceof UsageError ? 2 : 1;
    }
    stderr(`Error: ${err?.message || String(err)}`);
    return 1;
  }
}
