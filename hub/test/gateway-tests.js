'use strict';
/*
 * Phase 2A gateway tests: privacy masking, routing groups, profiles,
 * provider presets, quota. Pure unit tests for src/masking.js +
 * src/gateway.js, then end-to-end against the real hub server with a
 * local mock provider (echoes the prompt back, so placeholder
 * masking/restoration is directly observable).
 * Run: node test/gateway-tests.js
 */
const http = require('node:http');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { spawn } = require('node:child_process');

let passed = 0;
function check(name, cond, detail = '') {
  if (cond) { passed += 1; console.log(`PASS  ${name}`); }
  else { console.error(`FAIL  ${name} ${detail}`); process.exitCode = 1; throw new Error(`Test failed: ${name} ${detail}`); }
}

async function req(base, method, p, { token, body } = {}) {
  const r = await fetch(base + p, {
    method,
    headers: { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await r.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* raw */ }
  return { status: r.status, json, text, headers: r.headers };
}

// ================= pure: masking =================
function maskingUnitTests() {
  const m = require('../src/masking');
  const on = { enabled: true };

  const email = 'david.example+test@example.com';
  const anthropicKey = 'sk-ant-' + 'a'.repeat(40);
  const openaiKey = 'sk-proj-' + 'b'.repeat(40);
  const ghKey = 'ghp_' + 'c'.repeat(36);
  const ghPat = 'github_pat_' + 'd'.repeat(40);
  const awsKey = 'AKIA' + 'IOSFODNN7EXAMPLE';
  const googleKey = 'AIza' + 'e'.repeat(35);
  const slackKey = 'xoxb-' + '1234567890-abcdefghijkl';
  const bearer = 'abc123def456ghi789jkl012';
  const pem = '-----BEGIN PRIVATE KEY-----\nMIIBfakefakefake\n-----END PRIVATE KEY-----';
  const text = [
    `mail ${email} again ${email}`,
    `keys ${anthropicKey} ${openaiKey} ${ghKey} ${ghPat}`,
    `cloud ${awsKey} ${googleKey} ${slackKey}`,
    `Authorization: Bearer ${bearer}`,
    'api_key = hunter2secret99 and password: "correct horse battery"',
    'card 4242 4242 4242 4242 amex 3782 822463 10005',
    'iban DE89 3704 0044 0532 0130 00 compact GB29NWBK60161331926819',
    pem,
  ].join('\n');
  const r = m.maskText(text, on);
  for (const secret of [email, anthropicKey, openaiKey, ghKey, ghPat, awsKey,
    googleKey, slackKey, bearer, 'hunter2secret99', 'correct horse battery',
    '4242 4242 4242 4242', '3782 822463 10005',
    'DE89 3704 0044 0532 0130 00', 'GB29NWBK60161331926819', 'MIIBfakefakefake']) {
    check(`masking hides ${secret.slice(0, 12)}…`, !r.masked.includes(secret));
  }
  check('masking round-trip restores original exactly', r.restored === text);
  check('same value = same placeholder', (r.masked.match(/\{\{EMAIL_1\}\}/g) || []).length === 2);
  check('placeholder kinds present', /\{\{API_KEY_1\}\}/.test(r.masked)
    && /\{\{CARD_1\}\}/.test(r.masked) && /\{\{IBAN_1\}\}/.test(r.masked)
    && /\{\{PRIVATE_KEY_1\}\}/.test(r.masked));
  check('found carries no full values', r.found.every((f) => !('value' in f)
    && f.firstChars.length <= 3 && f.length > 0));

  // Luhn / IBAN checksum gates
  check('luhn valid/invalid', m.luhnValid('4242424242424242') && !m.luhnValid('4242424242424241'));
  check('iban mod-97 valid/invalid', m.ibanValid('DE89370400440532013000')
    && !m.ibanValid('DE89370400440532013001'));
  const invalid = m.maskText('card 4242 4242 4242 4241 iban DE89 3704 0044 0532 0130 01 order 1234567890123', on);
  check('invalid card/IBAN not masked', invalid.found.length === 0 && invalid.masked.includes('4242'));

  // never-mask, custom word/pattern
  const never = m.maskText(`mail ${email} or other@example.com`, { ...on, neverMask: [email] });
  check('never-mask exact value exempt', never.masked.includes(email) && !never.masked.includes('other@example.com'));
  const custom = m.maskText('Project Falcon, codename BlueHarbor-42, falcons fly',
    { ...on, customWords: ['Falcon'], customPatterns: [{ name: 'codename', pattern: 'BlueHarbor-\\d+' }] });
  check('custom word + pattern masked, plural untouched',
    !custom.masked.includes('Falcon') && !custom.masked.includes('BlueHarbor-42')
    && custom.masked.includes('falcons') && custom.restored.includes('BlueHarbor-42'));

  // warn / block modes
  const warnBlock = m.maskText(`${email} 4242424242424242`,
    { ...on, modes: { email: 'warn', card: 'block' } });
  check('warn leaves value, block reports kind',
    warnBlock.masked.includes(email) && warnBlock.blocked.join() === 'card'
    && warnBlock.found.some((f) => f.kind === 'email' && f.action === 'warn')
    && warnBlock.found.some((f) => f.kind === 'card' && f.action === 'block'));

  // invalid settings throw (fail-closed path in executeChat)
  let threw = false;
  try { m.createMasker({ enabled: true, customPatterns: [{ name: 'x', pattern: '([' }] }); } catch { threw = true; }
  check('invalid custom pattern throws', threw);
  threw = false;
  try { m.normalizeMaskingSettings({ modes: { email: 'hide' } }); } catch { threw = true; }
  check('invalid mode throws', threw);

  // deep walk: tool args in history, data URLs, no mutation
  const session = m.createMasker(on);
  const messages = [
    { role: 'user', content: `send to ${email}` },
    { role: 'assistant', content: null, tool_calls: [{ id: 'call_1', type: 'function', function: { name: 'send', arguments: JSON.stringify({ to: email }) } }] },
    { role: 'user', content: [{ type: 'image_url', image_url: { url: 'data:image/png;base64,iVBORw0KGgo=' } }] },
  ];
  const maskedMsgs = m.maskDeep(messages, session);
  check('maskDeep covers tool arguments in history',
    !JSON.stringify(maskedMsgs).includes(email)
    && JSON.stringify(maskedMsgs).includes('{{EMAIL_1}}'));
  check('maskDeep leaves data URLs + input untouched',
    maskedMsgs[2].content[0].image_url.url.startsWith('data:image/png')
    && JSON.stringify(messages).includes(email));

  // tool-argument restore stays valid JSON even with quotes
  const s2 = m.createMasker({ ...on, customWords: ['say "hi"'] });
  s2.maskText('please say "hi" now');
  const restoredArgs = m.restoreToolArguments('{"msg":"{{CUSTOM_1}}"}', s2.map);
  check('tool arguments restore as valid JSON',
    JSON.parse(restoredArgs).msg === 'say "hi"');

  // streaming restorer: placeholder split across chunks
  const s3 = m.createMasker(on);
  s3.maskText(`mail ${email}`);
  const sr = m.createStreamRestorer(s3.map);
  let out = '';
  for (const chunk of ['write to {', '{EMA', 'IL_1', '}} please', ' {', 'x']) out += sr.push(chunk);
  out += sr.flush();
  check('stream restorer handles split placeholder', out === `write to ${email} please {x`, out);

  // SSE restorer: content + tool-call argument fragments split
  const sse = m.createSseRestorer(s3.map);
  let sseOut = sse.push('data: {"id":"1","choices":[{"delta":{"content":"to {{EMA"}}]}\n\n');
  sseOut += sse.push('data: {"id":"1","choices":[{"delta":{"content":"IL_1}}","tool_calls":[{"index":0,"function":{"arguments":"{\\"to\\":\\"{{EMAIL_"}}]}}]}\n\n');
  sseOut += sse.push('data: {"id":"1","choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"1}}\\"}"}}]},"finish_reason":"tool_calls"}]}\n\ndata: [DONE]\n\n');
  sseOut += sse.flush();
  check('SSE restorer restores content + tool args, keeps DONE last',
    sseOut.includes(email) && !sseOut.includes('{{EMAIL')
    && sseOut.trimEnd().endsWith('data: [DONE]'), sseOut);

  // log entries never contain values
  const entries = m.maskingLogEntries(r.found, { alias: 'hub-cheap', hubKeyName: 'Sara' });
  check('masking log entries are value-free',
    entries.length === r.found.length
    && !JSON.stringify(entries).includes(email)
    && entries.every((e) => e.firstChars.length <= 3 && e.alias === 'hub-cheap'));
}

// ================= pure: gateway =================
function gatewayUnitTests() {
  const g = require('../src/gateway');

  const expectedTypes = ['anthropic', 'openai', 'openrouter', 'gemini', 'deepseek',
    'kimi', 'glm', 'minimax', 'qwen', 'mistral', 'groq', 'together', 'fireworks',
    'siliconflow', 'nvidia-nim', 'xai', 'voyage', 'ollama', 'lm-studio',
    'magnitude', 'localbotz-engine', 'custom-openai', 'custom-anthropic'];
  check('presets completeness (23 types)',
    expectedTypes.every((t) => g.PROVIDER_PRESETS[t])
    && Object.keys(g.PROVIDER_PRESETS).length === expectedTypes.length);
  const urls = {
    deepseek: 'https://api.deepseek.com/v1', kimi: 'https://api.moonshot.ai/v1',
    glm: 'https://open.bigmodel.cn/api/paas/v4', minimax: 'https://api.minimax.io/v1',
    qwen: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    mistral: 'https://api.mistral.ai/v1', groq: 'https://api.groq.com/openai/v1',
    together: 'https://api.together.xyz/v1',
    fireworks: 'https://api.fireworks.ai/inference/v1',
    siliconflow: 'https://api.siliconflow.com/v1',
    'nvidia-nim': 'https://integrate.api.nvidia.com/v1',
    xai: 'https://api.x.ai/v1', voyage: 'https://api.voyageai.com/v1',
    'lm-studio': 'http://localhost:1234/v1',
  };
  check('preset base URLs correct',
    Object.entries(urls).every(([t, u]) => g.PROVIDER_PRESETS[t].baseUrl === u));
  check('local types for plan gating',
    ['ollama', 'lm-studio', 'magnitude', 'localbotz-engine'].every((t) => g.isLocalProviderType(t))
    && !g.isLocalProviderType('deepseek') && !g.isLocalProviderType('custom-openai')
    && g.LOCAL_PROVIDER_TYPES.length === 4);
  check('anthropic-style types',
    g.isAnthropicStyleType('anthropic') && g.isAnthropicStyleType('custom-anthropic')
    && !g.isAnthropicStyleType('minimax') && !g.isAnthropicStyleType('custom'));
  check('preset shape', g.providerPresetsList().every((p) => p.type && p.label
    && ['openai', 'anthropic'].includes(p.apiStyle)
    && typeof p.local === 'boolean' && typeof p.keyRequired === 'boolean'
    && Array.isArray(p.defaultModels)));
  check('parseModelsResponse shapes',
    g.parseModelsResponse({ data: [{ id: 'a' }, { id: 'b' }] }).join() === 'a,b'
    && g.parseModelsResponse({ models: [{ name: 'llama' }] }).join() === 'llama'
    && g.parseModelsResponse(null).length === 0);

  // routing strategies
  const providers = [
    { id: 'p-cheap', name: 'Cheap', type: 'deepseek', enabled: true, priceInputPer1M: 1, priceOutputPer1M: 2, health: { status: 'ok' } },
    { id: 'p-pricey', name: 'Pricey', type: 'openai', enabled: true, priceInputPer1M: 5, priceOutputPer1M: 15, health: { status: 'ok' } },
    { id: 'p-unknown', name: 'Unknown', type: 'groq', enabled: true, priceInputPer1M: 0, priceOutputPer1M: 0, health: { status: 'ok' } },
    { id: 'p-local', name: 'Local', type: 'lm-studio', enabled: true, priceInputPer1M: 0, priceOutputPer1M: 0, health: { status: 'ok' } },
    { id: 'p-cool', name: 'Cooling', type: 'mistral', enabled: true, priceInputPer1M: 1, priceOutputPer1M: 1, health: { status: 'error', cooldownUntil: new Date(Date.now() + 60000).toISOString() } },
  ];
  const members = providers.map((p) => ({ providerId: p.id, model: 'm1' }));
  const usage = [
    { providerId: 'p-cheap', provider: 'Cheap', model: 'm1', status: 200, latencyMs: 900 },
    { providerId: 'p-pricey', provider: 'Pricey', model: 'm1', status: 200, latencyMs: 300 },
    { providerId: 'p-pricey', provider: 'Pricey', model: 'm1', status: 500, latencyMs: 300 },
    { providerId: 'p-local', provider: 'Local', model: 'm1', status: 200, latencyMs: 100 },
  ];
  const order = (strategy, extra = {}) => g.orderGroupMembers(
    { strategy, members }, { providers, usage, ...extra }).routes.map((r) => r.providerId);

  check('cheapest: local(0) < cheap < pricey < unknown last',
    order('cheapest').join() === 'p-local,p-cool,p-cheap,p-pricey,p-unknown', order('cheapest').join());
  check('fastest: avg latency, unknown last',
    order('fastest').slice(0, 3).join() === 'p-local,p-pricey,p-cheap'
    && order('fastest').slice(3).every((id) => ['p-unknown', 'p-cool'].includes(id)),
    order('fastest').join());
  const smart = order('smart');
  check('smart: healthy first, cooling last, low error before high',
    smart[smart.length - 1] === 'p-cool'
    && smart.indexOf('p-local') < smart.indexOf('p-pricey')
    && smart.indexOf('p-cheap') < smart.indexOf('p-pricey'), smart.join());
  const rr1 = g.orderGroupMembers({ strategy: 'round-robin', members, cursor: 0 }, { providers, usage });
  const rr2 = g.orderGroupMembers({ strategy: 'round-robin', members, cursor: rr1.nextCursor }, { providers, usage });
  check('round-robin rotates start + advances cursor',
    rr1.routes[0].providerId === 'p-cheap' && rr2.routes[0].providerId === 'p-pricey'
    && rr1.nextCursor === 1 && rr2.routes.length === members.length);

  // resolution: group: model, alias-group precedence, plain alias
  const state = {
    providers, usage,
    aliases: { 'hub-cheap': [{ providerId: 'p-pricey', model: 'm1' }] },
    routingGroups: [{ id: 'g1', name: 'Main', strategy: 'round-robin', cursor: 0, members }],
    aliasGroups: {},
  };
  check('resolve plain alias', g.resolveRoutes(state, 'hub-cheap').routes[0].providerId === 'p-pricey');
  check('resolve group:<id>', g.resolveRoutes(state, 'group:g1').routes.length === members.length);
  check('resolve unknown group = no routes', g.resolveRoutes(state, 'group:nope').routes.length === 0);
  // Service model direct route "<providerId>:<model>" (model may
  // itself contain colons, e.g. Ollama tags)
  const direct = g.resolveRoutes(state, 'p-cheap:qwen2.5:7b');
  check('resolve direct provider:model route',
    direct.via === 'direct' && direct.routes[0].providerId === 'p-cheap'
    && direct.routes[0].model === 'qwen2.5:7b');
  check('direct route needs a real provider',
    g.resolveRoutes(state, 'nope:model').routes.length === 0);
  state.aliasGroups = { 'hub-cheap': 'g1' };
  const viaGroup = g.resolveRoutes(state, 'hub-cheap', { advanceRoundRobin: true });
  check('alias-group takes precedence over alias routes',
    viaGroup.via === 'alias-group' && viaGroup.routes[0].providerId === 'p-cheap'
    && viaGroup.nextCursor === 1);
  check('peek does not advance round-robin',
    g.resolveRoutes(state, 'hub-cheap').nextCursor === null);
  check('modelAllowedForKey rules',
    g.modelAllowedForKey({ allowedAliases: [] }, viaGroup)
    && g.modelAllowedForKey({ allowedAliases: ['hub-cheap'] }, viaGroup)
    && g.modelAllowedForKey({ allowedAliases: ['g1'] }, viaGroup)
    && g.modelAllowedForKey({ allowedAliases: ['Main'] }, viaGroup)
    && !g.modelAllowedForKey({ allowedAliases: ['hub-fast'] }, viaGroup));

  // profiles
  const seeds = g.seedProfiles();
  check('seed profiles Budget/Focus/Quality with empty mappings',
    seeds.map((p) => p.name).join() === 'Budget,Focus,Quality'
    && seeds.every((p) => Object.keys(p.aliases).length === 0));
  const before = {
    aliases: { 'hub-cheap': [{ providerId: 'p-pricey', model: 'm1' }], 'hub-fast': [{ providerId: 'p-cheap', model: 'm1' }] },
    aliasGroups: { 'hub-fast': 'g1' },
  };
  const appliedSeed = g.applyProfileToState(before, seeds[0]);
  check('applying empty seed profile does not wipe routing',
    appliedSeed.aliases['hub-cheap'][0].providerId === 'p-pricey'
    && appliedSeed.aliasGroups['hub-fast'] === 'g1'
    && appliedSeed.activeProfileId === 'profile-budget');
  const applied = g.applyProfileToState(before, {
    id: 'prof-x',
    aliases: { 'hub-cheap': [{ providerId: 'p-local', model: 'm1' }] },
    aliasGroups: { 'hub-cheap': 'g1', 'hub-fast': null },
  });
  check('profile apply merges per-alias, clears null group',
    applied.aliases['hub-cheap'][0].providerId === 'p-local'
    && applied.aliases['hub-fast'][0].providerId === 'p-cheap'
    && applied.aliasGroups['hub-cheap'] === 'g1'
    && !('hub-fast' in applied.aliasGroups));

  // quota aggregates
  const now = new Date('2026-12-22T12:00:00Z');
  const rows = [
    { timestamp: now.toISOString(), hubKeyName: 'Sara', provider: 'Cheap', model: 'm1', status: 200, usage: { total_tokens: 100 }, estimatedCostUsd: 0.01 },
    { timestamp: now.toISOString(), hubKeyName: 'Sara', provider: 'Cheap', model: 'm1', status: 200, usage: { total_tokens: 50 }, estimatedCostUsd: 0.005 },
    { timestamp: new Date(now - 86400000).toISOString(), hubKeyName: 'Bot', provider: 'Local', model: 'm2', status: 200, usage: { total_tokens: 10 }, estimatedCostUsd: 0 },
    { timestamp: now.toISOString(), hubKeyName: 'Bot', provider: null, model: null, status: 502, usage: null, estimatedCostUsd: null },
  ];
  const quota = g.buildQuotaAggregates(rows, { now });
  check('quota byModel/byAgent/byDay',
    quota.byModel.length === 2
    && quota.byModel[0].model === 'm1' && quota.byModel[0].requests === 2
    && quota.byModel[0].tokens === 150 && quota.byModel[0].costUsd === 0.015
    && quota.byAgent.find((a) => a.hubKeyName === 'Bot').requests === 2
    && quota.byDay.length === 30
    && quota.byDay[29].day === '2026-12-22' && quota.byDay[29].requests === 3
    && quota.byDay[28].requests === 1);
}

// ================= integration =================
async function integrationTests() {
  let upstreamCalls = 0;
  let lastOpenAiBody = null;
  let lastAnthropic = null;
  const mock = http.createServer((req2, res) => {
    let data = '';
    req2.on('data', (c) => { data += c; });
    req2.on('end', () => {
      if (req2.url === '/v1/models') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({ object: 'list', data: [{ id: 'echo-model' }, { id: 'fail-model' }] }));
      }
      if (req2.url === '/v1/messages') {
        upstreamCalls += 1;
        const body = JSON.parse(data || '{}');
        lastAnthropic = { headers: req2.headers, body };
        const userText = (body.messages || []).map((mm) => mm.content).join(' ');
        if (body.stream) {
          const echo = `echo: ${userText}`;
          const cut = echo.indexOf('{{') >= 0 ? echo.indexOf('{{') + 4 : Math.ceil(echo.length / 2);
          res.writeHead(200, { 'Content-Type': 'text/event-stream' });
          res.write('event: message_start\ndata: {"type":"message_start","message":{"id":"msg_1","usage":{"input_tokens":5,"output_tokens":1}}}\n\n');
          res.write(`event: content_block_delta\ndata: ${JSON.stringify({ type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: echo.slice(0, cut) } })}\n\n`);
          res.write(`event: content_block_delta\ndata: ${JSON.stringify({ type: 'content_block_delta', index: 0, delta: { type: 'text_delta', text: echo.slice(cut) } })}\n\n`);
          res.write('event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":5}}\n\n');
          return res.end('event: message_stop\ndata: {"type":"message_stop"}\n\n');
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({
          id: 'msg_1', type: 'message', role: 'assistant', model: body.model,
          content: [{ type: 'text', text: `echo: ${userText}` }],
          stop_reason: 'end_turn', usage: { input_tokens: 5, output_tokens: 5 },
        }));
      }
      if (req2.url === '/v1/chat/completions') {
        upstreamCalls += 1;
        const body = JSON.parse(data || '{}');
        lastOpenAiBody = body;
        if (body.model === 'fail-model') {
          res.writeHead(429, { 'Content-Type': 'application/json' });
          return res.end(JSON.stringify({ error: { message: 'rate limited (mock)' } }));
        }
        const userText = (body.messages || []).map((mm) => (typeof mm.content === 'string' ? mm.content : '')).join(' ');
        if (body.stream) {
          const echo = `echo: ${userText}`;
          const cut = echo.indexOf('{{') >= 0 ? echo.indexOf('{{') + 5 : Math.ceil(echo.length / 2);
          res.writeHead(200, { 'Content-Type': 'text/event-stream' });
          res.write(`data: ${JSON.stringify({ id: 'x', choices: [{ delta: { content: echo.slice(0, cut) } }] })}\n\n`);
          res.write(`data: ${JSON.stringify({ id: 'x', choices: [{ delta: { content: echo.slice(cut) }, finish_reason: 'stop' }] })}\n\n`);
          return res.end('data: [DONE]\n\n');
        }
        if (userText.includes('TOOLCALL')) {
          const ph = (userText.match(/\{\{[A-Z_]+_\d+\}\}/) || ['{{EMAIL_1}}'])[0];
          res.writeHead(200, { 'Content-Type': 'application/json' });
          return res.end(JSON.stringify({
            id: 'chatcmpl-mock', object: 'chat.completion', model: body.model,
            choices: [{
              index: 0, finish_reason: 'tool_calls',
              message: {
                role: 'assistant', content: null,
                tool_calls: [{ id: 'call_1', type: 'function', function: { name: 'send', arguments: JSON.stringify({ to: ph }) } }],
              },
            }],
            usage: { prompt_tokens: 5, completion_tokens: 5, total_tokens: 10 },
          }));
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({
          id: 'chatcmpl-mock', object: 'chat.completion', model: body.model,
          choices: [{ index: 0, message: { role: 'assistant', content: `echo: ${userText}` }, finish_reason: 'stop' }],
          usage: { prompt_tokens: 5, completion_tokens: 5, total_tokens: 10 },
        }));
      }
      res.writeHead(404); res.end();
    });
  });
  await new Promise((r) => mock.listen(0, '127.0.0.1', r));
  const mockRoot = `http://127.0.0.1:${mock.address().port}`;
  const mockBase = `${mockRoot}/v1`;

  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'hub-gateway-test-'));
  async function startHub() {
    const proc = spawn(process.execPath, [path.join(__dirname, '..', 'server.js')], {
      env: { ...process.env, PORT: '0', HOST: '127.0.0.1', CREATOR_HUB_DATA_DIR: dataDir },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let base = null;
    proc.stdout.on('data', (d) => {
      const mm = String(d).match(/listening on http:\/\/127\.0\.0\.1:(\d+)/);
      if (mm) base = `http://127.0.0.1:${mm[1]}`;
    });
    proc.stderr.on('data', (d) => process.stderr.write(`[hub] ${d}`));
    for (let i = 0; i < 100 && !base; i += 1) await new Promise((r) => setTimeout(r, 50));
    if (!base) throw new Error('Hub did not start');
    return { proc, base };
  }

  let hub = await startHub();
  try {
    let r = await req(hub.base, 'POST', '/api/admin/setup', { body: { password: 'test-admin-pass' } });
    check('setup', r.status === 201);
    r = await req(hub.base, 'POST', '/api/admin/login', { body: { password: 'test-admin-pass' } });
    const admin = r.json.token;
    check('login', Boolean(admin));

    // presets endpoint + provider creation from presets
    r = await req(hub.base, 'GET', '/api/admin/provider-presets', { token: admin });
    check('provider-presets endpoint', r.status === 200 && r.json.presets.length === 23
      && r.json.presets.find((p) => p.type === 'deepseek').baseUrl === 'https://api.deepseek.com/v1'
      && r.json.presets.find((p) => p.type === 'lm-studio').local === true);
    r = await req(hub.base, 'POST', '/api/admin/providers', {
      token: admin, body: { name: 'DeepSeek mock', type: 'deepseek', baseUrl: mockBase, apiKey: 'ds-test-key', priceInputPer1M: 10, priceOutputPer1M: 10 },
    });
    check('deepseek preset provider created', r.status === 201);
    const provDs = r.json.provider.id;
    r = await req(hub.base, 'POST', '/api/admin/providers', {
      token: admin, body: { name: 'LM Studio mock', type: 'lm-studio', baseUrl: mockBase },
    });
    check('lm-studio local provider needs no key', r.status === 201 && r.json.provider.hasApiKey === false);
    const provLm = r.json.provider.id;
    r = await req(hub.base, 'POST', '/api/admin/providers', {
      token: admin, body: { name: 'Claude mock', type: 'anthropic', baseUrl: mockRoot, apiKey: 'sk-ant-test' },
    });
    const provClaude = r.json.provider.id;
    r = await req(hub.base, 'POST', '/api/admin/providers', {
      token: admin, body: { name: 'NoKey', type: 'groq', baseUrl: mockBase },
    });
    check('cloud preset without key rejected', r.status === 400);

    r = await req(hub.base, 'GET', `/api/admin/providers/${provDs}/models`, { token: admin });
    check('provider models fetch (openai style)', r.status === 200 && r.json.models.includes('echo-model'));
    r = await req(hub.base, 'GET', `/api/admin/providers/${provClaude}/models`, { token: admin });
    check('provider models fetch (anthropic style)', r.status === 200 && r.json.models.includes('echo-model'));

    r = await req(hub.base, 'PUT', '/api/admin/aliases', {
      token: admin,
      body: {
        aliases: {
          'hub-cheap': [{ providerId: provLm, model: 'echo-model' }],
          'hub-fast': [{ providerId: provDs, model: 'echo-model' }],
          'hub-quality': [{ providerId: provClaude, model: 'claude-echo' }],
        },
      },
    });
    check('aliases configured', r.status === 200);
    r = await req(hub.base, 'POST', '/api/admin/hub-keys', {
      token: admin, body: { name: 'Sara', role: 'coder', monthlyRequestBudget: 100 },
    });
    const hubKey = r.json.key;
    check('hub key created', Boolean(hubKey));

    const email = 'sara.private@example.com';
    const chat = (model, content, extra = {}) => req(hub.base, 'POST', '/v1/chat/completions', {
      token: hubKey, body: { model, messages: [{ role: 'user', content }], ...extra },
    });

    // masking off by default: prompt passes through
    r = await chat('hub-cheap', `mail ${email}`);
    check('masking off by default (upstream sees prompt)',
      r.status === 200 && JSON.stringify(lastOpenAiBody).includes(email));

    // masking tester does not log
    r = await req(hub.base, 'POST', '/api/admin/masking/test', {
      token: admin, body: { text: `mail ${email} card 4242424242424242` },
    });
    check('masking tester', r.status === 200 && !r.json.masked.includes(email)
      && r.json.found.length === 2 && r.json.restored.includes(email));
    r = await req(hub.base, 'GET', '/api/admin/masking', { token: admin });
    check('masking tester does not log', r.json.log.length === 0 && r.json.masking.enabled === false);

    // enable masking: upstream masked, reply restored, log value-free
    r = await req(hub.base, 'PUT', '/api/admin/masking', {
      token: admin, body: { masking: { enabled: true } },
    });
    check('masking enabled', r.status === 200 && r.json.masking.enabled === true);
    const secret = 'sk-proj-' + 'z'.repeat(40);
    r = await chat('hub-cheap', `mail ${email} key ${secret}`);
    check('upstream receives placeholders only',
      !JSON.stringify(lastOpenAiBody).includes(email)
      && !JSON.stringify(lastOpenAiBody).includes(secret)
      && JSON.stringify(lastOpenAiBody).includes('{{EMAIL_1}}'));
    check('reply restored', r.json.choices[0].message.content.includes(email)
      && r.json.choices[0].message.content.includes(secret));
    r = await req(hub.base, 'GET', '/api/admin/masking', { token: admin });
    check('masking log recorded without values',
      r.json.log.length >= 2 && !JSON.stringify(r.json.log).includes(email)
      && r.json.log[0].hubKeyName === 'Sara' && r.json.log[0].alias === 'hub-cheap');

    // block mode
    await req(hub.base, 'PUT', '/api/admin/masking', {
      token: admin, body: { masking: { modes: { card: 'block' } } },
    });
    const callsBeforeBlock = upstreamCalls;
    r = await chat('hub-cheap', 'pay 4242 4242 4242 4242 please');
    check('block mode refuses 400 privacy_blocked, no provider call',
      r.status === 400 && r.json.error.code === 'privacy_blocked'
      && r.json.error.kinds.join() === 'card' && upstreamCalls === callsBeforeBlock);

    // warn mode
    await req(hub.base, 'PUT', '/api/admin/masking', {
      token: admin, body: { masking: { modes: { card: 'mask', email: 'warn' } } },
    });
    r = await chat('hub-cheap', `mail ${email}`);
    check('warn mode proceeds unmasked + logs',
      r.status === 200 && JSON.stringify(lastOpenAiBody).includes(email));
    r = await req(hub.base, 'GET', '/api/admin/masking', { token: admin });
    check('warn logged', r.json.log.some((e) => e.kind === 'email' && e.action === 'warn'));
    await req(hub.base, 'PUT', '/api/admin/masking', {
      token: admin, body: { masking: { modes: { email: 'mask' } } },
    });

    // streaming restore (placeholder split by mock)
    r = await chat('hub-cheap', `mail ${email}`, { stream: true });
    check('streaming OpenAI restore across split placeholder',
      r.text.includes(email) && !r.text.includes('{{EMAIL') && r.text.includes('[DONE]'), r.text);

    // tool-call arguments restore
    r = await chat('hub-cheap', `TOOLCALL send to ${email}`);
    const args = JSON.parse(r.json.choices[0].message.tool_calls[0].function.arguments);
    check('tool-call arguments restored', args.to === email, JSON.stringify(args));

    // anthropic path masked + restored, non-stream and stream
    r = await chat('hub-quality', `mail ${email}`);
    check('anthropic upstream masked, x-api-key auth, reply restored',
      !JSON.stringify(lastAnthropic.body).includes(email)
      && lastAnthropic.headers['x-api-key'] === 'sk-ant-test'
      && r.json.choices[0].message.content.includes(email));
    r = await chat('hub-quality', `mail ${email}`, { stream: true });
    check('anthropic streaming restore', r.text.includes(email) && !r.text.includes('{{EMAIL'), r.text);

    // routing groups: cheapest (local first), round-robin rotation
    r = await req(hub.base, 'POST', '/api/admin/routing-groups', {
      token: admin,
      body: {
        name: 'Cheapest', strategy: 'cheapest',
        members: [{ providerId: provDs, model: 'echo-model' }, { providerId: provLm, model: 'echo-model' }],
      },
    });
    const cheapGroup = r.json.routingGroup.id;
    check('routing group created', r.status === 201);
    r = await chat(`group:${cheapGroup}`, 'hello');
    check('group:<id> cheapest serves local first',
      r.status === 200 && r.headers.get('x-creator-hub-provider') === 'LM Studio mock');

    r = await req(hub.base, 'POST', '/api/admin/routing-groups', {
      token: admin,
      body: {
        name: 'Rotate', strategy: 'round-robin',
        members: [{ providerId: provDs, model: 'echo-model' }, { providerId: provLm, model: 'echo-model' }],
      },
    });
    const rrGroup = r.json.routingGroup.id;
    const rrProviders = [];
    for (let i = 0; i < 2; i += 1) {
      r = await chat(`group:${rrGroup}`, 'hello'); // eslint-disable-line no-await-in-loop
      rrProviders.push(r.headers.get('x-creator-hub-provider'));
    }
    check('round-robin alternates providers',
      rrProviders[0] === 'DeepSeek mock' && rrProviders[1] === 'LM Studio mock', rrProviders.join());
    r = await req(hub.base, 'GET', '/api/admin/routing-groups', { token: admin });
    check('round-robin cursor persisted',
      r.json.routingGroups.find((g) => g.id === rrGroup).cursor === 2);

    // group failover: first member 429 -> second serves
    r = await req(hub.base, 'POST', '/api/admin/routing-groups', {
      token: admin,
      body: {
        name: 'Failover', strategy: 'smart',
        members: [{ providerId: provDs, model: 'fail-model' }, { providerId: provLm, model: 'echo-model' }],
      },
    });
    const foGroup = r.json.routingGroup.id;
    r = await chat(`group:${foGroup}`, 'hello');
    check('group failover across members',
      r.status === 200 && r.headers.get('x-creator-hub-provider') === 'LM Studio mock');

    // alias-group assignment precedence (hub-cheap alias -> LM, group -> rotate cursor 2 = DS first)
    r = await req(hub.base, 'PUT', '/api/admin/alias-groups', {
      token: admin, body: { aliasGroups: { 'hub-cheap': rrGroup } },
    });
    check('alias-group assigned', r.status === 200 && r.json.aliasGroups['hub-cheap'] === rrGroup);
    r = await chat('hub-cheap', 'hello');
    check('alias-group beats alias routes',
      r.headers.get('x-creator-hub-provider') === 'DeepSeek mock');
    await req(hub.base, 'PUT', '/api/admin/alias-groups', {
      token: admin, body: { aliasGroups: { 'hub-cheap': null } },
    });

    // profiles
    r = await req(hub.base, 'GET', '/api/admin/profiles', { token: admin });
    check('seed profiles listed', r.json.profiles.some((p) => p.name === 'Budget')
      && r.json.profiles.some((p) => p.name === 'Quality'));
    r = await req(hub.base, 'POST', '/api/admin/profiles', {
      token: admin,
      body: { name: 'Cheap mode', description: 'test', aliasGroups: { 'hub-cheap': cheapGroup }, aliases: {} },
    });
    const profileId = r.json.profile.id;
    check('profile created', r.status === 201);
    r = await req(hub.base, 'POST', `/api/admin/profiles/${profileId}/apply`, { token: admin });
    check('profile apply switches aliasGroups + active',
      r.status === 200 && r.json.aliasGroups['hub-cheap'] === cheapGroup
      && r.json.activeProfileId === profileId);
    r = await req(hub.base, 'PUT', '/api/admin/aliases', {
      token: admin,
      body: { aliases: { 'hub-cheap': [{ providerId: provLm, model: 'echo-model' }] } },
    });
    check('manual alias edit clears active profile', r.json.activeProfileId === null);
    r = await req(hub.base, 'DELETE', `/api/admin/profiles/${profileId}`, { token: admin });
    check('profile deleted', r.status === 200);

    // quota
    r = await req(hub.base, 'GET', '/api/admin/quota', { token: admin });
    check('quota shape',
      r.status === 200 && Array.isArray(r.json.providers)
      && r.json.providers[0].budget && typeof r.json.providers[0].budget.exceeded === 'boolean'
      && r.json.hubKeys[0].requestsUsed > 0 && r.json.hubKeys[0].resetAt
      && r.json.byModel.some((mm) => mm.model === 'echo-model')
      && r.json.byAgent.some((a) => a.hubKeyName === 'Sara')
      && r.json.byDay.length === 30);

    // fail-closed: corrupt stored masking pattern, restart, refuse
    hub.proc.kill();
    await new Promise((res2) => hub.proc.on('exit', res2));
    const storeFile = path.join(dataDir, 'store.json');
    const stored = JSON.parse(fs.readFileSync(storeFile, 'utf8'));
    stored.settings.masking.enabled = true;
    stored.settings.masking.customPatterns = [{ name: 'broken', pattern: '([' }];
    fs.writeFileSync(storeFile, JSON.stringify(stored, null, 2));
    hub = await startHub();
    r = await req(hub.base, 'POST', '/api/admin/login', { body: { password: 'test-admin-pass' } });
    check('hub restarts with persisted state', Boolean(r.json.token));
    const callsBeforeFail = upstreamCalls;
    r = await req(hub.base, 'POST', '/v1/chat/completions', {
      token: hubKey,
      body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hello' }] },
    });
    check('masking failure is fail-closed 500, no provider call',
      r.status === 500 && r.json.error.code === 'masking_failed'
      && upstreamCalls === callsBeforeFail, JSON.stringify(r.json));
  } finally {
    hub.proc.kill();
    mock.close();
  }
}

async function main() {
  maskingUnitTests();
  gatewayUnitTests();
  await integrationTests();
  console.log(`\nAll ${passed} gateway checks passed.`);
}

main().catch((e) => { console.error(e); process.exit(1); });
