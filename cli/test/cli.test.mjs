/*
 * LocalBotz CLI tests — node:test, no dependencies, no live hub.
 * Run from the repo root:  node --test cli/test/
 * or from cli/:            npm test
 * Built by the Webginet Team (www.webginet.com).
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import { Readable } from 'node:stream';

import { parseArgs, UsageError, MAIN_HELP, COMMAND_HELP, VERSION } from '../lib/args.js';
import { createHubClient, HubError, resolveHubConfig } from '../lib/hub.js';
import {
  applyProposal,
  collectContext,
  extractCodeProposal,
  validateRelativePath,
} from '../lib/code.js';
import { run } from '../lib/cli.js';

// ---------- helpers ----------

function mockFetch(routes) {
  const calls = [];
  const fetchImpl = async (url, init = {}) => {
    calls.push({ url: String(url), init });
    for (const [match, handler] of routes) {
      if (String(url).includes(match)) {
        const { status = 200, body } = typeof handler === 'function'
          ? handler(String(url), init)
          : handler;
        return {
          ok: status >= 200 && status < 300,
          status,
          statusText: '',
          text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
        };
      }
    }
    throw new Error(`mockFetch: no route for ${url}`);
  };
  return { fetchImpl, calls };
}

function capture() {
  const out = [];
  const err = [];
  return {
    out,
    err,
    stdout: (t) => out.push(t),
    stderr: (t) => err.push(t),
    text: () => out.join('\n'),
    errText: () => err.join('\n'),
  };
}

const ENV = { LOCALBOTZ_HUB_KEY: 'ch_testkey', LOCALBOTZ_HUB_URL: 'http://127.0.0.1:18722' };
const noStdin = () => {
  const s = Readable.from([]);
  s.isTTY = true;
  return s;
};
const pipedStdin = (text) => {
  const s = Readable.from([text]);
  s.isTTY = false;
  return s;
};

function chatReply(content) {
  return { body: { choices: [{ message: { role: 'assistant', content } }] } };
}

// ---------- arg parsing ----------

test('parseArgs: chat with prompt and model', () => {
  const parsed = parseArgs(['chat', 'hello', 'world', '--model', 'hub-quality']);
  assert.equal(parsed.command, 'chat');
  assert.deepEqual(parsed.positionals, ['hello', 'world']);
  assert.equal(parsed.options.model, 'hub-quality');
});

test('parseArgs: --flag=value form and code --apply', () => {
  const parsed = parseArgs(['code', 'fix it', '--dir=./app', '--apply']);
  assert.equal(parsed.command, 'code');
  assert.equal(parsed.options.dir, './app');
  assert.equal(parsed.options.apply, true);
});

test('parseArgs: help and version forms', () => {
  assert.equal(parseArgs([]).help, true);
  assert.equal(parseArgs(['--help']).help, true);
  assert.equal(parseArgs(['-h']).help, true);
  assert.equal(parseArgs(['--version']).version, true);
  assert.equal(parseArgs(['-v']).version, true);
  const cmdHelp = parseArgs(['code', '--help']);
  assert.equal(cmdHelp.command, 'code');
  assert.equal(cmdHelp.help, true);
  assert.equal(parseArgs(['help', 'models']).command, 'models');
});

test('parseArgs: rejects unknown command/option and bad values', () => {
  assert.throws(() => parseArgs(['bogus']), UsageError);
  assert.throws(() => parseArgs(['chat', 'x', '--nope']), UsageError);
  assert.throws(() => parseArgs(['chat', 'x', '--model']), UsageError);
  assert.throws(() => parseArgs(['chat', 'x', '--temperature', '9']), UsageError);
  assert.throws(() => parseArgs(['usage', '--range', 'year']), UsageError);
  assert.throws(() => parseArgs(['models', 'extra']), UsageError);
  assert.throws(() => parseArgs(['code']), UsageError); // task required
  assert.throws(() => parseArgs(['chat', 'x', '--apply']), UsageError);
});

test('parseArgs: "--" keeps flag-like prompt text literal', () => {
  const parsed = parseArgs(['chat', '--', '--help', 'is a flag']);
  assert.deepEqual(parsed.positionals, ['--help', 'is a flag']);
  assert.equal(parsed.help, false);
});

// ---------- help output ----------

test('help text covers commands, env vars and safety', () => {
  for (const word of ['chat', 'code', 'models', 'usage', 'LOCALBOTZ_HUB_KEY', 'LOCALBOTZ_HUB_URL']) {
    assert.ok(MAIN_HELP.includes(word), `main help mentions ${word}`);
  }
  assert.ok(COMMAND_HELP.code.includes('--apply'));
  assert.ok(COMMAND_HELP.code.includes('NOTHING is written'));
  assert.ok(COMMAND_HELP.usage.includes('LOCALBOTZ_HUB_TOKEN'));
});

test('run: --help, <cmd> --help and --version exit 0', async () => {
  let io = capture();
  assert.equal(await run(['--help'], { ...io, stdin: noStdin(), env: {} }), 0);
  assert.ok(io.text().includes('LocalBotz CLI'));

  io = capture();
  assert.equal(await run(['code', '--help'], { ...io, stdin: noStdin(), env: {} }), 0);
  assert.ok(io.text().includes('localbotz code'));

  io = capture();
  assert.equal(await run(['--version'], { ...io, stdin: noStdin(), env: {} }), 0);
  assert.equal(io.text(), `localbotz ${VERSION}`);
});

test('run: unknown command is a usage error (exit 2)', async () => {
  const io = capture();
  assert.equal(await run(['bogus'], { ...io, stdin: noStdin(), env: {} }), 2);
  assert.ok(io.errText().includes('Unknown command'));
});

// ---------- config / errors ----------

test('resolveHubConfig: defaults and env overrides', () => {
  assert.equal(resolveHubConfig({ env: {} }).baseUrl, 'http://127.0.0.1:18722');
  const cfg = resolveHubConfig({ env: { LOCALBOTZ_HUB_URL: 'http://localhost:9999/' } });
  assert.equal(cfg.baseUrl, 'http://localhost:9999');
});

test('run: missing hub key gives a clear error, no network call', async () => {
  const io = capture();
  const { fetchImpl, calls } = mockFetch([]);
  const code = await run(['chat', 'hi'], { ...io, stdin: noStdin(), env: {}, fetchImpl });
  assert.equal(code, 1);
  assert.ok(io.errText().includes('LOCALBOTZ_HUB_KEY'));
  assert.equal(calls.length, 0);
});

test('run: unreachable hub gives a clear error', async () => {
  const io = capture();
  const fetchImpl = async () => {
    const err = new Error('fetch failed');
    err.cause = { code: 'ECONNREFUSED' };
    throw err;
  };
  const code = await run(['models'], { ...io, stdin: noStdin(), env: ENV, fetchImpl });
  assert.equal(code, 1);
  assert.ok(io.errText().includes('Cannot reach the LocalBotz hub'));
  assert.ok(io.errText().includes('18722'));
});

test('hub client: HTTP 401 surfaces hub message plus key hint', async () => {
  const { fetchImpl } = mockFetch([
    ['/v1/models', { status: 401, body: { error: { code: 'invalid_hub_key', message: 'Missing or invalid hub key.' } } }],
  ]);
  const client = createHubClient({ baseUrl: 'http://x', hubKey: 'bad', fetchImpl });
  await assert.rejects(client.models(), (err) => {
    assert.ok(err instanceof HubError);
    assert.equal(err.status, 401);
    assert.ok(err.message.includes('invalid hub key'));
    assert.ok(err.message.includes('LOCALBOTZ_HUB_KEY'));
    return true;
  });
});

// ---------- models / chat / usage with mock fetch ----------

test('run: models lists aliases and sends the hub key', async () => {
  const io = capture();
  const { fetchImpl, calls } = mockFetch([
    ['/v1/models', { body: { object: 'list', data: [{ id: 'hub-fast', owned_by: 'creator-hub' }, { id: 'hub-quality' }] } }],
  ]);
  const code = await run(['models'], { ...io, stdin: noStdin(), env: ENV, fetchImpl });
  assert.equal(code, 0);
  assert.ok(io.text().includes('hub-fast'));
  assert.ok(io.text().includes('hub-quality'));
  assert.equal(calls[0].url, 'http://127.0.0.1:18722/v1/models');
  assert.equal(calls[0].init.headers.authorization, 'Bearer ch_testkey');
});

test('run: chat sends OpenAI-compatible body and prints reply', async () => {
  const io = capture();
  const { fetchImpl, calls } = mockFetch([['/v1/chat/completions', chatReply('Hello from the hub.')]]);
  const code = await run(['chat', 'Say hello'], { ...io, stdin: noStdin(), env: ENV, fetchImpl });
  assert.equal(code, 0);
  assert.equal(io.text(), 'Hello from the hub.');
  const body = JSON.parse(calls[0].init.body);
  assert.equal(body.model, 'hub-fast'); // default
  assert.deepEqual(body.messages, [{ role: 'user', content: 'Say hello' }]);
});

test('run: chat combines prompt argument with piped stdin', async () => {
  const io = capture();
  const { fetchImpl, calls } = mockFetch([['/v1/chat/completions', chatReply('Summary.')]]);
  const code = await run(['chat', 'Summarize:'], {
    ...io, stdin: pipedStdin('long text here'), env: ENV, fetchImpl,
  });
  assert.equal(code, 0);
  const body = JSON.parse(calls[0].init.body);
  assert.ok(body.messages[0].content.includes('Summarize:'));
  assert.ok(body.messages[0].content.includes('long text here'));
});

test('run: chat with piped stdin only, and empty prompt is usage error', async () => {
  let io = capture();
  const { fetchImpl, calls } = mockFetch([['/v1/chat/completions', chatReply('ok')]]);
  assert.equal(await run(['chat'], { ...io, stdin: pipedStdin('just this'), env: ENV, fetchImpl }), 0);
  assert.equal(JSON.parse(calls[0].init.body).messages[0].content, 'just this');

  io = capture();
  assert.equal(await run(['chat'], { ...io, stdin: noStdin(), env: ENV, fetchImpl }), 2);
});

test('run: usage with hub key hits /v1/usage', async () => {
  const io = capture();
  const { fetchImpl, calls } = mockFetch([
    ['/v1/usage', { body: { hubKey: 'cli', month: '2026-12', requestsThisMonth: 7, monthlyRequestBudget: 100, tokensThisMonth: 1234, estimatedCostThisMonthUsd: 0.0123 } }],
  ]);
  const code = await run(['usage'], { ...io, stdin: noStdin(), env: ENV, fetchImpl });
  assert.equal(code, 0);
  assert.ok(calls[0].url.endsWith('/v1/usage'));
  assert.ok(io.text().includes('Requests this month: 7 of 100'));
  assert.ok(io.text().includes('LOCALBOTZ_HUB_TOKEN'));
});

test('run: usage with admin token hits analytics route with range', async () => {
  const io = capture();
  const { fetchImpl, calls } = mockFetch([
    ['/api/admin/usage/analytics', { body: { totals: { requests: 3, errors: 0, failovers: 1, inputTokens: 10, outputTokens: 5, cachedTokens: 2, totalTokens: 15, estimatedCostUsd: 0.001 }, models: ['hub-fast'] } }],
  ]);
  const env = { ...ENV, LOCALBOTZ_HUB_TOKEN: 'admintoken' };
  const code = await run(['usage', '--range', 'all'], { ...io, stdin: noStdin(), env, fetchImpl });
  assert.equal(code, 0);
  assert.ok(calls[0].url.includes('/api/admin/usage/analytics?range=all'));
  assert.equal(calls[0].init.headers.authorization, 'Bearer admintoken');
  assert.ok(io.text().includes('Total tokens:    15'));
});

// ---------- code proposal extraction & safety ----------

test('extractCodeProposal: fenced JSON, bare JSON, and prose-wrapped JSON', () => {
  const fenced = extractCodeProposal(
    'Here you go:\n```json\n{"summary":"s","files":[{"path":"a.js","content":"x"}]}\n```\nDone.',
  );
  assert.equal(fenced.summary, 's');
  assert.deepEqual(fenced.files, [{ path: 'a.js', content: 'x' }]);

  const bare = extractCodeProposal('{"files":[{"path":"src/b.py","content":"y"}]}');
  assert.equal(bare.files[0].path, 'src/b.py');

  assert.throws(() => extractCodeProposal('no json here'), /No strict JSON proposal/);
  assert.throws(() => extractCodeProposal('{"files":[]}'), /no files/);
  assert.throws(() => extractCodeProposal('{"files":[{"path":"a.js"}]}'), /content/);
});

test('validateRelativePath: rejects traversal and absolute paths', () => {
  for (const bad of ['../evil.js', 'a/../../evil.js', '/etc/passwd', 'C:\\windows\\evil.js',
    '\\\\server\\share\\evil.js', '.git/config', '', 'a//b.js']) {
    assert.throws(() => validateRelativePath(bad), /Nothing was written/, bad);
  }
  assert.equal(validateRelativePath('src/app.js'), 'src/app.js');
  assert.equal(validateRelativePath('src\\app.js'), 'src/app.js'); // windows separators normalized
});

test('extractCodeProposal: traversal in proposal is rejected wholesale', () => {
  const reply = '```json\n{"files":[{"path":"ok.js","content":"1"},{"path":"../evil.js","content":"2"}]}\n```';
  assert.throws(() => extractCodeProposal(reply), /escapes the project/);
});

test('applyProposal: writes files, backs up overwritten ones', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-cli-'));
  try {
    fs.writeFileSync(path.join(dir, 'a.js'), 'old');
    const { written, backupDir } = applyProposal(dir, {
      summary: '',
      files: [
        { path: 'a.js', content: 'new' },
        { path: 'src/b.js', content: 'created' },
      ],
    });
    assert.deepEqual(written, ['a.js', 'src/b.js']);
    assert.equal(fs.readFileSync(path.join(dir, 'a.js'), 'utf8'), 'new');
    assert.equal(fs.readFileSync(path.join(dir, 'src/b.js'), 'utf8'), 'created');
    assert.ok(backupDir && backupDir.includes('.localbotz-backup'));
    assert.equal(fs.readFileSync(path.join(backupDir, 'a.js'), 'utf8'), 'old');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('applyProposal: symlink escape is rejected before writing', (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-cli-'));
  const outside = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-out-'));
  try {
    try {
      fs.symlinkSync(outside, path.join(dir, 'link'), 'junction');
    } catch {
      t.skip('symlinks not permitted in this environment');
      return;
    }
    assert.throws(
      () => applyProposal(dir, { summary: '', files: [{ path: 'link/evil.js', content: 'x' }] }),
      /symlink/,
    );
    assert.equal(fs.existsSync(path.join(outside, 'evil.js')), false);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
    fs.rmSync(outside, { recursive: true, force: true });
  }
});

test('collectContext: tree + small relevant files, skips node_modules', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-cli-'));
  try {
    fs.mkdirSync(path.join(dir, 'node_modules'));
    fs.writeFileSync(path.join(dir, 'node_modules', 'dep.js'), 'x');
    fs.writeFileSync(path.join(dir, 'login.js'), 'function login() {}');
    fs.writeFileSync(path.join(dir, 'package.json'), '{"name":"demo"}');
    const { tree, included } = collectContext(dir, 'fix login validation');
    assert.ok(tree.includes('login.js'));
    assert.ok(!tree.some((p) => p.includes('node_modules')));
    assert.ok(included.some((f) => f.path === 'login.js'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---------- code command end-to-end (mock hub) ----------

test('run: code without --apply prints summary and writes nothing', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-cli-'));
  try {
    fs.writeFileSync(path.join(dir, 'a.js'), 'old');
    const reply = '```json\n{"summary":"Update a","files":[{"path":"a.js","content":"new"}]}\n```';
    const { fetchImpl, calls } = mockFetch([['/v1/chat/completions', chatReply(reply)]]);
    const io = capture();
    const code = await run(['code', 'update a', '--dir', dir], {
      ...io, stdin: noStdin(), env: ENV, fetchImpl,
    });
    assert.equal(code, 0);
    assert.ok(io.text().includes('Update a'));
    assert.ok(io.text().includes('modify  a.js'));
    assert.ok(io.text().includes('Nothing was written'));
    assert.equal(fs.readFileSync(path.join(dir, 'a.js'), 'utf8'), 'old');
    const body = JSON.parse(calls[0].init.body);
    assert.equal(body.model, 'hub-quality'); // code default
    assert.ok(body.messages[1].content.includes('a.js')); // file-tree context sent
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('run: code --apply writes files and notes the backup', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-cli-'));
  try {
    fs.writeFileSync(path.join(dir, 'a.js'), 'old');
    const reply = '{"summary":"Update a","files":[{"path":"a.js","content":"new"}]}';
    const { fetchImpl } = mockFetch([['/v1/chat/completions', chatReply(reply)]]);
    const io = capture();
    const code = await run(['code', 'update a', '--dir', dir, '--apply'], {
      ...io, stdin: noStdin(), env: ENV, fetchImpl,
    });
    assert.equal(code, 0);
    assert.equal(fs.readFileSync(path.join(dir, 'a.js'), 'utf8'), 'new');
    assert.ok(io.text().includes('Applied 1 file(s)'));
    assert.ok(io.text().includes('.localbotz-backup'));
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('run: code --apply refuses a non-JSON reply and writes nothing', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'localbotz-cli-'));
  try {
    fs.writeFileSync(path.join(dir, 'a.js'), 'old');
    const { fetchImpl } = mockFetch([
      ['/v1/chat/completions', chatReply('Sure! Just edit a.js yourself.')],
    ]);
    const io = capture();
    const code = await run(['code', 'update a', '--dir', dir, '--apply'], {
      ...io, stdin: noStdin(), env: ENV, fetchImpl,
    });
    assert.equal(code, 1);
    assert.ok(io.errText().includes('No strict JSON proposal'));
    assert.equal(fs.readFileSync(path.join(dir, 'a.js'), 'utf8'), 'old');
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

// ---------- AI Employees commands ----------

test('parseArgs: assign @employee with type', () => {
  const parsed = parseArgs(
    ['assign', '@maya', 'Write a launch post', '--type', 'marketing']);
  assert.equal(parsed.command, 'assign');
  assert.deepEqual(parsed.positionals,
    ['@maya', 'Write a launch post']);
  assert.equal(parsed.options.type, 'marketing');
});

test('parseArgs: assign needs employee and task; wait needs code', () => {
  assert.throws(() => parseArgs(['assign', '@maya']), UsageError);
  assert.throws(() => parseArgs(['wait']), UsageError);
  const parsed = parseArgs(['wait', 'V-0012', '--timeout', '30']);
  assert.equal(parsed.options.timeout, 30);
});

test('run: assign posts to /v1/tasks with agent key header', async () => {
  const { fetchImpl, calls } = mockFetch([
    ['/v1/tasks', { status: 201, body: { task: {
      code: 'M-0001', employee: 'maya', status: 'done',
      title: 'Write a launch post', answer: 'Here it is.',
      files: [] } } }],
  ]);
  const io = capture();
  const code = await run(
    ['assign', '@maya', 'Write a launch post', '--type', 'marketing'],
    { ...io, stdin: noStdin(), fetchImpl,
      env: { LOCALBOTZ_AGENT_KEY: 'lbz_emp_test' } });
  assert.equal(code, 0);
  assert.ok(io.text().includes('M-0001'));
  assert.ok(io.text().includes('Here it is.'));
  assert.equal(
    calls[0].init.headers['X-LocalBotz-Agent-Key'], 'lbz_emp_test');
  const sent = JSON.parse(calls[0].init.body);
  assert.equal(sent.employee, 'maya');
  assert.equal(sent.type, 'marketing');
});

test('run: employees without agent key explains setup', async () => {
  const io = capture();
  const code = await run(['employees'],
    { ...io, stdin: noStdin(), env: {},
      fetchImpl: async () => { throw new Error('no network'); } });
  assert.equal(code, 2);
  assert.ok(io.errText().includes('LOCALBOTZ_AGENT_KEY'));
});
