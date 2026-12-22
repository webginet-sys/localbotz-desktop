'use strict';
/*
 * Creator Hub v0.4 automated tests.
 * Spins up a local mock OpenAI-compatible provider and the hub itself
 * (temp data dir, ephemeral ports), then proves the core behaviours.
 * Run: npm test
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

async function main() {
  // ---------- v0.4 licensing unit tests (test keypair, not the release key) ----------
  const lic = require('../src/license');
  const testPair = lic.generateKeypair();
  const officeLic = lic.issueLicense({ tier: 'office', seats: 10, issuedTo: 'Test Office' }, testPair.privateKeyPem);
  const soloLic = lic.issueLicense({ tier: 'solo' }, testPair.privateKeyPem);
  const expiredLic = lic.issueLicense({ tier: 'office', seats: 10, expiresAt: new Date(Date.now() - 86400000).toISOString() }, testPair.privateKeyPem);
  const vOk = lic.verifyLicenseKey(officeLic.key, testPair.publicKeyPem);
  check('license issue/verify roundtrip', vOk.ok && vOk.payload.tier === 'office' && vOk.payload.seats === 10 && vOk.payload.issuedTo === 'Test Office');
  const tampered = officeLic.key.slice(0, -4) + (officeLic.key.endsWith('AAAA') ? 'BBBB' : 'AAAA');
  check('tampered license key rejected', lic.verifyLicenseKey(tampered, testPair.publicKeyPem).ok === false);
  const otherPair = lic.generateKeypair();
  check('license signed by wrong key rejected', lic.verifyLicenseKey(officeLic.key, otherPair.publicKeyPem).ok === false);
  const nowIso = new Date().toISOString();
  const trialState = lic.licenseState({ hubKeys: [{ enabled: true }], license: null, trialStartedAt: nowIso }, new Date(), testPair.publicKeyPem);
  check('trial state: 14 days, solo seats, API allowed', trialState.status === 'trial' && trialState.seats === 2 && trialState.apiAllowed && trialState.trialDaysLeft >= 13);
  const oldTrial = new Date(Date.now() - 20 * 86400000).toISOString();
  const expiredState = lic.licenseState({ hubKeys: [], license: null, trialStartedAt: oldTrial }, new Date(), testPair.publicKeyPem);
  check('trial expiry state blocks API', expiredState.status === 'expired' && expiredState.apiAllowed === false);
  const graceState = lic.licenseState({ hubKeys: [], license: { key: expiredLic.key, activatedAt: nowIso }, trialStartedAt: oldTrial }, new Date(), testPair.publicKeyPem);
  check('7-day offline grace after license expiry', graceState.status === 'grace' && graceState.apiAllowed && graceState.graceDaysLeft >= 5);
  const longExpiredLic = lic.issueLicense({ tier: 'office', seats: 10, expiresAt: new Date(Date.now() - 10 * 86400000).toISOString() }, testPair.privateKeyPem);
  const expiredLicState = lic.licenseState({ hubKeys: [], license: { key: longExpiredLic.key, activatedAt: nowIso }, trialStartedAt: oldTrial }, new Date(), testPair.publicKeyPem);
  check('expired license past grace = read-only, API blocked', expiredLicState.status === 'expired' && expiredLicState.apiAllowed === false && /grace period over/.test(expiredLicState.licenseProblem));
  const deviceLic = lic.issueLicense({ tier: 'solo', device: 'some-other-device' }, testPair.privateKeyPem);
  const deviceState = lic.licenseState({ hubKeys: [], license: { key: deviceLic.key, activatedAt: nowIso }, trialStartedAt: oldTrial }, new Date(), testPair.publicKeyPem);
  check('device-bound license rejected on other device', deviceState.apiAllowed === false && /different device/.test(deviceState.licenseProblem));

  // ---------- usage analytics unit tests (seeded rows) ----------
  const stats = require('../src/usageStats');
  const now = new Date('2026-12-22T12:00:00Z');
  const day = (offset, extra = {}) => ({
    timestamp: new Date(now.getTime() - offset * 86400000).toISOString(),
    alias: 'hub-cheap', provider: 'Mock', model: 'ok-model', status: 200,
    latencyMs: 2000, durationMs: 2000, streamed: true, ttftMs: 500,
    usage: { prompt_tokens: 100, completion_tokens: 50, total_tokens: 150,
             prompt_tokens_details: { cached_tokens: 40 } },
    estimatedCostUsd: 0.01, ...extra,
  });
  const seeded = [
    day(0), day(0, { model: 'other-model', usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 } }),
    day(1), day(2), day(4), // gap at day 3 -> streak 3
    day(400), // outside heatmap year
  ];
  let agg = stats.aggregateUsage(seeded, { range: 'today', now });
  check('analytics today totals', agg.totals.requests === 2 && agg.totals.inputTokens === 110
    && agg.totals.outputTokens === 55 && agg.totals.cachedTokens === 40);
  check('analytics speed/TTFT math', agg.totals.avgTtftMs === 500
    && agg.totals.avgGenerationSpeedTokPerSec === 18.3); // avg(50/1.5s, 5/1.5s)
  agg = stats.aggregateUsage(seeded, { range: 'all', model: 'ok-model', now });
  check('analytics model filter + all-time', agg.totals.requests === 5 && agg.models.length === 2);
  check('analytics heatmap 365 + past-year tokens', agg.daily.length === 365
    && agg.tokensPastYear === 150 * 4 && agg.daily[364].requests === 1);
  check('analytics streak stops at gap', agg.streakDays === 3);
  const noToday = stats.aggregateUsage([day(1), day(2)], { range: 'today', now });
  check('analytics streak counts through yesterday', noToday.streakDays === 2 && noToday.totals.requests === 0);
  check('cached tokens: anthropic shape', stats.cachedTokensOf({ cache_read_input_tokens: 7 }) === 7);
  check('estimate labeled shape', stats.estimateUsage('x'.repeat(40), 'y'.repeat(20)).total_tokens === 15);
  check('speed null when unmeasured', stats.generationSpeed({ usage: null, durationMs: 0 }) === null);

  // ---- mock provider: model "fail-model" -> 429, "ok-model" -> success ----
  let anthropicLast = null;
  let flakyCount = 0;
  const mock = http.createServer((req2, res) => {
    let data = '';
    req2.on('data', (c) => { data += c; });
    req2.on('end', () => {
      if (req2.url === '/v1/models') {
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({ object: 'list', data: [{ id: 'ok-model' }] }));
      }
      if (req2.url === '/v1/messages') {
        // Anthropic Messages API mock
        const body = JSON.parse(data || '{}');
        anthropicLast = { headers: req2.headers, body };
        if (body.model === 'claude-fail') {
          res.writeHead(429, { 'Content-Type': 'application/json' });
          return res.end(JSON.stringify({ type: 'error', error: { type: 'rate_limit_error', message: 'rate limited (mock)' } }));
        }
        if (body.stream) {
          res.writeHead(200, { 'Content-Type': 'text/event-stream' });
          res.write('event: message_start\ndata: {"type":"message_start","message":{"id":"msg_mock","usage":{"input_tokens":12,"output_tokens":1}}}\n\n');
          res.write('event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Hello from "}}\n\n');
          res.write('event: content_block_delta\ndata: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Claude mock"}}\n\n');
          res.write('event: message_delta\ndata: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":6}}\n\n');
          return res.end('event: message_stop\ndata: {"type":"message_stop"}\n\n');
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({
          id: 'msg_mock', type: 'message', role: 'assistant', model: body.model,
          content: [{ type: 'text', text: 'Hello from Claude mock' }],
          stop_reason: 'end_turn', usage: { input_tokens: 12, output_tokens: 6 },
        }));
      }
      if (req2.url === '/v1/chat/completions') {
        const body = JSON.parse(data || '{}');
        if (body.model === 'flaky-model') {
          flakyCount += 1;
          if (flakyCount === 1) {
            res.writeHead(500, { 'Content-Type': 'application/json' });
            return res.end(JSON.stringify({ error: { message: 'boom once (mock)' } }));
          }
        }
        if (body.model === 'fail-model') {
          res.writeHead(429, { 'Content-Type': 'application/json' });
          return res.end(JSON.stringify({ error: { message: 'rate limited (mock)' } }));
        }
        if (body.stream) {
          res.writeHead(200, { 'Content-Type': 'text/event-stream' });
          res.write('data: {"id":"x","choices":[{"delta":{"content":"Hel"}}]}\n\n');
          res.write('data: {"id":"x","choices":[{"delta":{"content":"lo"}}]}\n\n');
          return res.end('data: [DONE]\n\n');
        }
        res.writeHead(200, { 'Content-Type': 'application/json' });
        return res.end(JSON.stringify({
          id: 'chatcmpl-mock', object: 'chat.completion', model: body.model,
          choices: [{ index: 0, message: { role: 'assistant', content: 'Hello from mock' }, finish_reason: 'stop' }],
          usage: { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 },
        }));
      }
      res.writeHead(404); res.end();
    });
  });
  await new Promise((r) => mock.listen(0, '127.0.0.1', r));
  const mockBase = `http://127.0.0.1:${mock.address().port}/v1`;

  // ---- hub subprocess ----
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'creator-hub-test-'));
  async function startHub() {
    const proc = spawn(process.execPath, [path.join(__dirname, '..', 'server.js')], {
      env: { ...process.env, PORT: '0', HOST: '127.0.0.1', CREATOR_HUB_DATA_DIR: dataDir, CREATOR_HUB_JOB_RETRY_MS: '10', CREATOR_HUB_LICENSE_PUBLIC_KEY: testPair.publicKeyPem },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let base = null;
    proc.stdout.on('data', (d) => {
      const m = String(d).match(/listening on http:\/\/127\.0\.0\.1:(\d+)/);
      if (m) base = `http://127.0.0.1:${m[1]}`;
    });
    proc.stderr.on('data', (d) => process.stderr.write(`[hub] ${d}`));
    for (let i = 0; i < 100 && !base; i += 1) await new Promise((r) => setTimeout(r, 50));
    if (!base) throw new Error('Hub did not start');
    return { proc, base };
  }
  const firstStart = await startHub();
  let hub = firstStart.proc;
  let hubBase = firstStart.base;

  try {
    // 1. health + setup required
    let r = await req(hubBase, 'GET', '/healthz');
    check('healthz ok', r.status === 200 && r.json.ok === true);
    r = await req(hubBase, 'GET', '/api/admin/status');
    check('first run requires setup', r.json.setupRequired === true);

    // 2. admin setup + login (wrong password rejected)
    r = await req(hubBase, 'POST', '/api/admin/setup', { body: { password: 'test-admin-pass' } });
    check('admin setup', r.status === 201);
    r = await req(hubBase, 'POST', '/api/admin/login', { body: { password: 'wrong-password' } });
    check('wrong admin password rejected', r.status === 401);
    r = await req(hubBase, 'POST', '/api/admin/login', { body: { password: 'test-admin-pass' } });
    check('admin login', r.status === 200 && Boolean(r.json.token));
    const admin = r.json.token;
    r = await req(hubBase, 'GET', '/api/admin/license', { token: admin });
    check('fresh install starts 14-day trial', r.status === 200 && r.json.license.status === 'trial' && r.json.license.seats === 2 && r.json.license.apiAllowed === true);
    r = await req(hubBase, 'POST', '/api/admin/license/activate', { token: admin, body: { key: tampered } });
    check('tampered license activation rejected', r.status === 400 && r.json.error.code === 'invalid_license');
    r = await req(hubBase, 'POST', '/api/admin/license/activate', { token: admin, body: { key: officeLic.key } });
    check('office license activation via admin API', r.status === 200 && r.json.license.status === 'licensed' && r.json.license.tier === 'office' && r.json.license.seats === 10);
    r = await req(hubBase, 'GET', '/api/admin/doctor', { token: admin });
    check('doctor flags empty setup', r.status === 200
      && r.json.issues.some((i) => i.code === 'no_providers')
      && r.json.issues.some((i) => i.code === 'alias_no_routes'));

    // 3. add two providers pointing at the mock; key encrypted at rest
    const secretKey = 'sk-test-SECRET-do-not-store-plaintext';
    r = await req(hubBase, 'POST', '/api/admin/providers', {
      token: admin,
      body: { name: 'Mock A', type: 'custom', baseUrl: mockBase, apiKey: secretKey },
    });
    check('provider A added', r.status === 201 && r.json.provider.hasApiKey === true);
    const provA = r.json.provider.id;
    check('provider API never returns the key', !JSON.stringify(r.json).includes(secretKey));

    r = await req(hubBase, 'POST', '/api/admin/providers', {
      token: admin,
      body: { name: 'Mock B', type: 'custom', baseUrl: mockBase, apiKey: secretKey },
    });
    const provB = r.json.provider.id;

    const storeText = fs.readFileSync(path.join(dataDir, 'store.json'), 'utf8');
    check('provider key encrypted at rest (not plaintext in store)', !storeText.includes(secretKey) && storeText.includes('aes-256-gcm'));
    check('admin password hashed at rest', !storeText.includes('test-admin-pass') && storeText.includes('scrypt:'));

    r = await req(hubBase, 'POST', `/api/admin/providers/${provA}/test`, { token: admin });
    check('provider health test', r.status === 200 && r.json.ok === true);

    // 4. aliases: hub-fast fails over A(fail-model 429) -> B(ok-model);
    //    hub-cheap goes straight to ok-model.
    r = await req(hubBase, 'PUT', '/api/admin/aliases', {
      token: admin,
      body: {
        aliases: {
          'hub-cheap': [{ providerId: provB, model: 'ok-model' }],
          'hub-fast': [
            { providerId: provA, model: 'fail-model' },
            { providerId: provB, model: 'ok-model' },
          ],
          'hub-quality': [{ providerId: provB, model: 'ok-model' }],
        },
      },
    });
    check('aliases configured', r.status === 200);

    // 5. hub key creation (shown once, hashed at rest)
    r = await req(hubBase, 'POST', '/api/admin/hub-keys', {
      token: admin,
      body: { name: 'Sara — video team', role: 'video', monthlyRequestBudget: 0, allowedAliases: [] },
    });
    check('hub key created', r.status === 201 && r.json.key.startsWith('ch_'));
    const saraKey = r.json.key;
    const saraId = r.json.hubKey.id;
    const storeText2 = fs.readFileSync(path.join(dataDir, 'store.json'), 'utf8');
    check('hub key stored hashed only', !storeText2.includes(saraKey));

    // 6. models list + successful proxied completion
    r = await req(hubBase, 'GET', '/v1/models', { token: saraKey });
    check('GET /v1/models lists aliases', r.status === 200 && r.json.data.some((m) => m.id === 'hub-cheap'));

    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: saraKey,
      body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('proxied completion succeeds', r.status === 200 && r.json.choices[0].message.content === 'Hello from mock');
    check('response identifies serving provider', r.headers.get('x-creator-hub-provider') === 'Mock B');

    // 7. failover: first route 429 -> second route serves
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: saraKey,
      body: { model: 'hub-fast', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('failover on 429 to next route', r.status === 200 && r.headers.get('x-creator-hub-provider') === 'Mock B');

    // 8. streaming passthrough
    const streamRes = await fetch(`${hubBase}/v1/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${saraKey}` },
      body: JSON.stringify({ model: 'hub-cheap', stream: true, messages: [{ role: 'user', content: 'hi' }] }),
    });
    const streamText = await streamRes.text();
    check('streaming passthrough', streamRes.status === 200 && streamText.includes('Hel') && streamText.includes('[DONE]'));

    // 9. budget cap: budget=1 key, first ok, second rejected
    r = await req(hubBase, 'POST', '/api/admin/hub-keys', {
      token: admin,
      body: { name: 'Budget Bob', role: 'office', monthlyRequestBudget: 1, allowedAliases: ['hub-cheap'] },
    });
    const bobKey = r.json.key;
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: bobKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('budget key first request ok', r.status === 200);
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: bobKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hi again' }] },
    });
    check('budget cap enforced', r.status === 429 && r.json.error.code === 'hub_budget_exceeded');

    // 10. allowed-alias restriction
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: bobKey, body: { model: 'hub-quality', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('disallowed alias rejected', r.status === 403 && r.json.error.code === 'alias_not_allowed');

    // 11. disabled key rejection
    r = await req(hubBase, 'PATCH', `/api/admin/hub-keys/${saraId}`, { token: admin, body: { enabled: false } });
    check('hub key disabled by admin', r.status === 200 && r.json.hubKey.enabled === false);
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: saraKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('disabled key rejected', r.status === 403 && r.json.error.code === 'hub_key_disabled');

    // 12. invalid key + usage logging
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: 'ch_not-a-real-key', body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('invalid hub key rejected', r.status === 401);

    r = await req(hubBase, 'GET', '/api/admin/usage', { token: admin });
    check('usage logged with tokens', r.status === 200 && r.json.totals.requestsThisMonth >= 4 && r.json.totals.tokensThisMonth >= 45);
    check('per-employee usage present', Boolean(r.json.perKey['Sara — video team']));
    check('usage stats: today/month/failover totals', r.json.totals.requestsToday >= 4 && r.json.totals.failoversThisMonth >= 1 && r.json.totals.activeProviders === 2);
    check('usage stats: per-provider + 14-day series', Boolean(r.json.perProvider['Mock B']) && Array.isArray(r.json.daily) && r.json.daily.length === 14);
    r = await req(hubBase, 'GET', '/api/admin/usage/analytics?range=today', { token: admin });
    check('analytics endpoint today + heatmap', r.status === 200 && r.json.totals.requests >= 4
      && r.json.daily.length === 365 && r.json.streakDays >= 1 && r.json.models.includes('ok-model'));
    check('analytics records ttft + estimated stream usage', r.json.totals.avgTtftMs !== null
      && r.json.totals.estimatedRows >= 1);
    r = await req(hubBase, 'GET', '/api/admin/usage/analytics?range=all&model=nope', { token: admin });
    check('analytics model filter empty', r.status === 200 && r.json.totals.requests === 0);
    r = await req(hubBase, 'PUT', '/api/admin/settings', { token: admin, body: { cooldownSeconds: 30 } });
    check('settings update (cooldown)', r.status === 200 && r.json.settings.cooldownSeconds === 30);

    // ---------- v0.3 feature-parity batch ----------
    // cooldown 0 so job-retry tests are not blocked by provider cooldown
    r = await req(hubBase, 'PUT', '/api/admin/settings', { token: admin, body: { cooldownSeconds: 0, jobStallMinutes: 5 } });
    check('settings update (job stall minutes)', r.status === 200 && r.json.settings.jobStallMinutes === 5);

    r = await req(hubBase, 'POST', '/api/admin/hub-keys', {
      token: admin,
      body: { name: 'V03 Tester', role: 'coder', monthlyRequestBudget: 0, allowedAliases: [] },
    });
    const testerKey = r.json.key;
    check('v0.3 tester hub key created', r.status === 201 && testerKey.startsWith('ch_'));

    const mockRoot = mockBase.replace(/\/v1$/, '');

    // multiple entries of the same provider type, routed between them
    r = await req(hubBase, 'POST', '/api/admin/providers', {
      token: admin,
      body: { name: 'Gemini main', type: 'gemini', baseUrl: mockBase, apiKey: 'gemini-key-one' },
    });
    const gemOne = r.json.provider.id;
    r = await req(hubBase, 'POST', '/api/admin/providers', {
      token: admin,
      body: { name: 'Gemini backup', type: 'gemini', baseUrl: mockBase, apiKey: 'gemini-key-two' },
    });
    const gemTwo = r.json.provider.id;
    check('multiple same-type providers (two Gemini entries)', Boolean(gemOne) && Boolean(gemTwo) && gemOne !== gemTwo);

    // Anthropic provider with prices
    r = await req(hubBase, 'POST', '/api/admin/providers', {
      token: admin,
      body: {
        name: 'Claude main', type: 'anthropic', baseUrl: mockRoot,
        apiKey: 'sk-ant-test-key', priceInputPer1M: 3, priceOutputPer1M: 15,
      },
    });
    check('anthropic provider added with prices', r.status === 201
      && r.json.provider.type === 'anthropic' && r.json.provider.priceInputPer1M === 3);
    const claudeProv = r.json.provider.id;
    r = await req(hubBase, 'POST', `/api/admin/providers/${claudeProv}/test`, { token: admin });
    check('anthropic provider health test', r.status === 200 && r.json.ok === true);

    // Magnitude local provider: no API key required
    r = await req(hubBase, 'POST', '/api/admin/providers', {
      token: admin,
      body: { name: 'Magnitude local', type: 'magnitude', baseUrl: mockBase },
    });
    check('magnitude provider added without API key', r.status === 201
      && r.json.provider.type === 'magnitude' && r.json.provider.hasApiKey === false);
    const magProv = r.json.provider.id;

    // prices on Mock B for cost estimation (10 in / 20 out per 1M)
    r = await req(hubBase, 'PATCH', `/api/admin/providers/${provB}`, {
      token: admin, body: { priceInputPer1M: 10, priceOutputPer1M: 20 },
    });
    check('provider prices updated', r.status === 200 && r.json.provider.priceOutputPer1M === 20);

    // aliases for v0.3 routes (keep existing ones)
    r = await req(hubBase, 'GET', '/api/admin/aliases', { token: admin });
    const allAliases = r.json.aliases;
    allAliases['hub-gemini'] = [
      { providerId: gemOne, model: 'fail-model' },
      { providerId: gemTwo, model: 'ok-model' },
    ];
    allAliases['hub-claude'] = [{ providerId: claudeProv, model: 'claude-test-model' }];
    allAliases['hub-local'] = [{ providerId: magProv, model: 'ok-model' }];
    allAliases['hub-flaky'] = [{ providerId: provB, model: 'flaky-model' }];
    allAliases['hub-failonly'] = [{ providerId: provA, model: 'fail-model' }];
    r = await req(hubBase, 'PUT', '/api/admin/aliases', { token: admin, body: { aliases: allAliases } });
    check('v0.3 aliases configured', r.status === 200);

    // failover between two Gemini entries
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey, body: { model: 'hub-gemini', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('failover between same-type provider entries', r.status === 200
      && r.headers.get('x-creator-hub-provider') === 'Gemini backup');

    // Anthropic translation incl. system message + official headers
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey,
      body: {
        model: 'hub-claude',
        messages: [
          { role: 'system', content: 'You are helpful.' },
          { role: 'user', content: 'Say hello' },
        ],
      },
    });
    check('anthropic chat translated to OpenAI shape', r.status === 200
      && r.json.choices[0].message.content === 'Hello from Claude mock'
      && r.json.usage.total_tokens === 18 && r.json.choices[0].finish_reason === 'stop');
    check('anthropic request used official headers + system field', anthropicLast
      && anthropicLast.headers['x-api-key'] === 'sk-ant-test-key'
      && anthropicLast.headers['anthropic-version'] === '2023-06-01'
      && anthropicLast.body.system === 'You are helpful.'
      && anthropicLast.body.messages.length === 1
      && anthropicLast.body.max_tokens >= 1);

    // Anthropic streaming translation
    const aStream = await fetch(`${hubBase}/v1/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${testerKey}` },
      body: JSON.stringify({ model: 'hub-claude', stream: true, messages: [{ role: 'user', content: 'hi' }] }),
    });
    const aStreamText = await aStream.text();
    check('anthropic streaming translated to OpenAI chunks', aStream.status === 200
      && aStreamText.includes('Hello from ') && aStreamText.includes('Claude mock')
      && aStreamText.includes('[DONE]'));

    // Magnitude route serves + zero estimated cost
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey, body: { model: 'hub-local', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('magnitude provider serves chat', r.status === 200
      && r.headers.get('x-creator-hub-provider') === 'Magnitude local');

    // cost estimation: hub-cheap via Mock B (10 prompt + 5 completion tokens,
    // $10/$20 per 1M => $0.0002) and totals/per-employee include estimates
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'hi' }] },
    });
    check('priced provider chat ok', r.status === 200);
    r = await req(hubBase, 'GET', '/api/admin/usage', { token: admin });
    const magUsage = r.json.recent.find((u) => u.provider === 'Magnitude local');
    check('magnitude usage estimated cost is zero', magUsage && magUsage.estimatedCostUsd === 0);
    check('estimated cost totals + per-employee', r.json.totals.estimatedCostThisMonthUsd >= 0.0002
      && r.json.perKey['V03 Tester'].estimatedCostUsd >= 0.0002);
    const claudeUsage = r.json.recent.find((u) => u.provider === 'Claude main' && !u.streamed);
    check('anthropic estimated cost from prices', claudeUsage
      && Math.abs(claudeUsage.estimatedCostUsd - 0.000126) < 1e-9);

    // own-usage endpoint (used by MCP hub_usage)
    r = await req(hubBase, 'GET', '/v1/usage', { token: testerKey });
    check('hub-key own usage endpoint', r.status === 200 && r.json.requestsThisMonth >= 4);

    // job queue: submit -> done with result
    r = await req(hubBase, 'POST', '/v1/jobs', {
      token: testerKey,
      body: { alias: 'hub-cheap', messages: [{ role: 'user', content: 'job hi' }], priority: 1 },
    });
    check('job submitted (202 queued/running)', r.status === 202 && Boolean(r.json.job.id));
    const jobId = r.json.job.id;
    let job = null;
    for (let i = 0; i < 100; i += 1) {
      const jr = await req(hubBase, 'GET', `/v1/jobs/${jobId}`, { token: testerKey });
      job = jr.json.job;
      if (job.status === 'done' || job.status === 'failed') break;
      await new Promise((res2) => setTimeout(res2, 50));
    }
    check('job completes with stored result', job && job.status === 'done'
      && job.result.choices[0].message.content === 'Hello from mock'
      && typeof job.durationMs === 'number' && job.stalled === false);

    // job retry once: flaky provider fails first attempt, succeeds on retry
    r = await req(hubBase, 'POST', '/v1/jobs', {
      token: testerKey, body: { alias: 'hub-flaky', messages: [{ role: 'user', content: 'retry me' }] },
    });
    const flakyJobId = r.json.job.id;
    let flakyJob = null;
    for (let i = 0; i < 100; i += 1) {
      const jr = await req(hubBase, 'GET', `/v1/jobs/${flakyJobId}`, { token: testerKey });
      flakyJob = jr.json.job;
      if (flakyJob.status === 'done' || flakyJob.status === 'failed') break;
      await new Promise((res2) => setTimeout(res2, 50));
    }
    check('job retries once then succeeds', flakyJob && flakyJob.status === 'done' && flakyJob.attempts === 2);

    // job failure after retry + doctor sees it; other keys cannot read the job
    r = await req(hubBase, 'POST', '/v1/jobs', {
      token: testerKey, body: { alias: 'hub-failonly', messages: [{ role: 'user', content: 'doomed' }] },
    });
    const failJobId = r.json.job.id;
    let failJob = null;
    for (let i = 0; i < 100; i += 1) {
      const jr = await req(hubBase, 'GET', `/v1/jobs/${failJobId}`, { token: testerKey });
      failJob = jr.json.job;
      if (failJob.status === 'done' || failJob.status === 'failed') break;
      await new Promise((res2) => setTimeout(res2, 50));
    }
    check('job fails after one retry', failJob && failJob.status === 'failed' && failJob.attempts === 2);
    r = await req(hubBase, 'GET', `/v1/jobs/${jobId}`, { token: bobKey });
    check('job not visible to another hub key', r.status === 404);

    r = await req(hubBase, 'GET', '/api/admin/jobs', { token: admin });
    check('admin jobs list + counts', r.status === 200 && r.json.counts.done >= 2 && r.json.counts.failed >= 1);

    const storeJobs = JSON.parse(fs.readFileSync(path.join(dataDir, 'store.json'), 'utf8')).jobs;
    check('jobs persisted in store', Array.isArray(storeJobs)
      && storeJobs.some((j) => j.id === jobId && j.status === 'done' && j.result));

    r = await req(hubBase, 'GET', '/api/admin/doctor', { token: admin });
    check('doctor flags budget + job failures', r.json.issues.some((i) => i.code === 'budget_almost_used')
      && r.json.issues.some((i) => i.code === 'job_failures')
      && r.json.issues.every((i) => i.severity && i.title && i.fix));

    // live snapshot for the control-room screens
    r = await req(hubBase, 'GET', '/api/admin/live');
    check('live endpoint requires admin auth', r.status === 401);
    r = await req(hubBase, 'GET', '/api/admin/live', { token: admin });
    const live = r.json;
    check('live shape: providers/aliases/hubKeys/recent/jobs/alerts/totals',
      r.status === 200
      && Array.isArray(live.providers) && live.providers.some((p) => p.name === 'Mock B' && p.hasApiKey === true && !('apiKeyEnc' in p))
      && Boolean(live.aliases['hub-cheap'])
      && Array.isArray(live.hubKeys) && Array.isArray(live.recent)
      && Array.isArray(live.jobs) && Array.isArray(live.alerts)
      && Boolean(live.totals) && Boolean(live.counts));
    const liveTester = live.hubKeys.find((k) => k.name === 'V03 Tester');
    check('live hub-key month stats', Boolean(liveTester)
      && liveTester.month.requests >= 4 && liveTester.month.tokens > 0
      && liveTester.month.errors >= 1 && liveTester.month.estimatedCostUsd >= 0.0002);
    check('live recent/jobs capped at 50, newest first',
      live.recent.length <= 50 && live.jobs.length <= 50
      && (live.recent.length < 2 || live.recent[0].timestamp >= live.recent[live.recent.length - 1].timestamp));
    check('live job counts', live.counts.done >= 2 && live.counts.failed >= 1
      && live.counts.queued === 0 && live.counts.running === 0 && live.counts.stalled === 0);
    check('live totals', live.totals.requestsToday >= 4
      && live.totals.requestsThisMonth >= live.totals.requestsToday
      && live.totals.failoversThisMonth >= 1 && live.totals.errorsThisMonth >= 1
      && live.totals.estimatedCostThisMonthUsd >= 0.0002
      && live.totals.activeProviders >= 2 && live.totals.activeHubKeys >= 1);
    check('live alerts are doctor issues', live.alerts.length > 0
      && live.alerts.every((i) => i.severity && i.code && i.title));

    // MCP server: initialize, tools/list, tools/call against this hub.
    // A mock LocalBotz sidecar proves the youtube_* tools forward with
    // the sidecar bearer token (the YouTube key itself never leaves
    // the sidecar's secret store).
    let sidecarAuth = null;
    let sidecarPath = null;
    const mockSidecar = http.createServer((req2, res) => {
      let data = '';
      req2.on('data', (c) => { data += c; });
      req2.on('end', () => {
        sidecarAuth = req2.headers.authorization;
        sidecarPath = req2.url;
        res.writeHead(200, { 'Content-Type': 'application/json' });
        if (req2.url === '/youtube/outliers') {
          return res.end(JSON.stringify({
            channel: { title: 'Mock Channel' }, median_views: 1000,
            outlier_threshold_ratio: 3, outlier_count: 1,
            videos: [{ title: 'Big Video', views: 9000, outlier_ratio: 9 }],
          }));
        }
        return res.end(JSON.stringify({ ok: true }));
      });
    });
    await new Promise((res2) => mockSidecar.listen(0, '127.0.0.1', res2));
    const mcp = spawn(process.execPath, [path.join(__dirname, '..', 'mcp-server.js')], {
      env: {
        ...process.env, CREATOR_HUB_URL: hubBase, CREATOR_HUB_KEY: testerKey,
        LOCALBOTZ_SIDECAR_URL: `http://127.0.0.1:${mockSidecar.address().port}`,
        LOCALBOTZ_SIDECAR_TOKEN: 'test-sidecar-token',
      },
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    const mcpPending = new Map();
    let mcpBuffer = '';
    mcp.stdout.setEncoding('utf8');
    mcp.stdout.on('data', (d) => {
      mcpBuffer += d;
      let idx;
      while ((idx = mcpBuffer.indexOf('\n')) >= 0) {
        const line = mcpBuffer.slice(0, idx).trim();
        mcpBuffer = mcpBuffer.slice(idx + 1);
        if (!line) continue;
        const msg = JSON.parse(line);
        if (mcpPending.has(msg.id)) { mcpPending.get(msg.id)(msg); mcpPending.delete(msg.id); }
      }
    });
    const mcpCall = (id, method, params) => new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`MCP timeout: ${method}`)), 8000);
      mcpPending.set(id, (msg) => { clearTimeout(timer); resolve(msg); });
      mcp.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', id, method, params })}\n`);
    });
    try {
      let m = await mcpCall(1, 'initialize', { protocolVersion: '2024-11-05', capabilities: {}, clientInfo: { name: 'test', version: '0' } });
      check('mcp initialize', m.result && m.result.serverInfo.name === 'creator-hub');
      mcp.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' })}\n`);
      m = await mcpCall(2, 'tools/list', {});
      const toolNames = m.result.tools.map((t) => t.name);
      check('mcp tools/list', ['hub_chat', 'hub_models', 'hub_usage', 'hub_health', 'hub_submit_job', 'hub_job_status',
        'youtube_outliers', 'youtube_titles', 'youtube_competitors', 'youtube_trends', 'youtube_transcript']
        .every((n) => toolNames.includes(n)));
      m = await mcpCall(3, 'tools/call', { name: 'hub_models', arguments: {} });
      check('mcp hub_models call', m.result.isError === false && m.result.content[0].text.includes('hub-cheap'));
      m = await mcpCall(4, 'tools/call', { name: 'hub_chat', arguments: { alias: 'hub-local', prompt: 'hello via mcp' } });
      check('mcp hub_chat call', m.result.isError === false && m.result.content[0].text === 'Hello from mock');
      m = await mcpCall(5, 'tools/call', { name: 'hub_submit_job', arguments: { alias: 'hub-cheap', prompt: 'mcp job' } });
      const mcpJobId = m.result.structuredContent.job.id;
      check('mcp hub_submit_job call', m.result.isError === false && Boolean(mcpJobId));
      let mcpJobDone = false;
      for (let i = 0; i < 40 && !mcpJobDone; i += 1) {
        const sm = await mcpCall(100 + i, 'tools/call', { name: 'hub_job_status', arguments: { jobId: mcpJobId } });
        if (sm.result.structuredContent.job.status === 'done') mcpJobDone = true;
        else await new Promise((res2) => setTimeout(res2, 50));
      }
      check('mcp hub_job_status reaches done', mcpJobDone);
      m = await mcpCall(6, 'tools/call', { name: 'youtube_outliers', arguments: { channel: '@mock' } });
      check('mcp youtube_outliers forwards to sidecar', m.result.isError === false
        && m.result.content[0].text.includes('Mock Channel')
        && m.result.content[0].text.includes('9x')
        && sidecarPath === '/youtube/outliers'
        && sidecarAuth === 'Bearer test-sidecar-token');
      m = await mcpCall(7, 'tools/call', { name: 'youtube_competitors', arguments: { channels: ['@only-one'] } });
      check('mcp youtube_competitors validates 2-5 channels', m.result.isError === true
        && /2-5/.test(m.result.content[0].text));
    } finally {
      mcp.kill('SIGTERM');
      mockSidecar.close();
    }

    // restart persistence: jobs + keys survive a hub restart on same data dir
    hub.kill('SIGTERM');
    await new Promise((res2) => setTimeout(res2, 300));
    const restarted = await startHub();
    hub = restarted.proc;
    hubBase = restarted.base;
    r = await req(hubBase, 'POST', '/api/admin/login', { body: { password: 'test-admin-pass' } });
    const admin2 = r.json.token;
    r = await req(hubBase, 'GET', '/api/admin/jobs', { token: admin2 });
    check('jobs survive hub restart', r.status === 200
      && r.json.jobs.some((j) => j.id === jobId && j.status === 'done'));
    r = await req(hubBase, 'GET', `/v1/jobs/${jobId}`, { token: testerKey });
    check('hub key + job readable after restart', r.status === 200 && r.json.job.status === 'done');

    // ---------- v0.4 seat enforcement + expiry gating ----------
    r = await req(hubBase, 'POST', '/api/admin/license/activate', { token: admin2, body: { key: soloLic.key } });
    check('downgrade to solo license activates', r.status === 200 && r.json.license.seats === 2 && r.json.license.seatsUsed >= 2);
    r = await req(hubBase, 'POST', '/api/admin/hub-keys', { token: admin2, body: { name: 'One Too Many', role: 'office' } });
    check('seat limit blocks new hub key', r.status === 403 && r.json.error.code === 'seat_limit_reached');
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'grandfathered' }] },
    });
    check('existing keys keep working over seat limit (grandfathered)', r.status === 200);
    r = await req(hubBase, 'POST', '/api/admin/license/deactivate', { token: admin2, body: {} });
    check('license deactivation returns to trial', r.status === 200 && r.json.license.status === 'trial');

    // expire the trial in the persisted store, restart, API must pause (402)
    hub.kill('SIGTERM');
    await new Promise((res2) => setTimeout(res2, 300));
    const storePath = path.join(dataDir, 'store.json');
    const persisted = JSON.parse(fs.readFileSync(storePath, 'utf8'));
    persisted.trialStartedAt = new Date(Date.now() - 20 * 86400000).toISOString();
    fs.writeFileSync(storePath, JSON.stringify(persisted, null, 2));
    const restarted2 = await startHub();
    hub = restarted2.proc; hubBase = restarted2.base;
    r = await req(hubBase, 'POST', '/api/admin/login', { body: { password: 'test-admin-pass' } });
    const admin3 = r.json.token;
    r = await req(hubBase, 'GET', '/api/admin/license', { token: admin3 });
    check('expired trial reported after restart', r.json.license.status === 'expired' && r.json.license.apiAllowed === false);
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'blocked' }] },
    });
    check('hub API returns 402 after trial expiry', r.status === 402 && r.json.error.code === 'license_expired');
    r = await req(hubBase, 'GET', '/healthz');
    check('health endpoint still works when expired', r.status === 200 && r.json.license === 'expired');
    const dashExpired = await fetch(`${hubBase}/`);
    check('dashboard still opens when expired', dashExpired.status === 200);
    r = await req(hubBase, 'POST', '/api/admin/license/activate', { token: admin3, body: { key: expiredLic.key } });
    check('expired license key activation rejected', r.status === 400 && r.json.error.code === 'license_expired');
    r = await req(hubBase, 'POST', '/api/admin/license/activate', { token: admin3, body: { key: officeLic.key } });
    check('valid license reactivates hub', r.status === 200 && r.json.license.status === 'licensed');
    r = await req(hubBase, 'POST', '/v1/chat/completions', {
      token: testerKey, body: { model: 'hub-cheap', messages: [{ role: 'user', content: 'back' }] },
    });
    check('hub API works again after activation', r.status === 200);

    // 12b. network settings (Settings > Network)
    r = await req(hubBase, 'GET', '/api/admin/settings', { token: admin3 });
    check('network defaults loopback + require key',
      r.json.network.networkAccess === false && r.json.network.requireApiKey === true &&
      r.json.network.listeningHost === '127.0.0.1');
    r = await req(hubBase, 'PUT', '/api/admin/settings', { token: admin3,
      body: { networkAccess: true, bindAddress: '0.0.0.0', remoteWebInterface: true } });
    check('network access saved (HOST env override in tests)',
      r.status === 200 && r.json.settings.networkAccess === true && r.json.restartRequired === false);
    r = await req(hubBase, 'PUT', '/api/admin/settings', { token: admin3,
      body: { bindAddress: '203.0.113.9' } });
    check('foreign bind address rejected', r.status === 400);
    r = await req(hubBase, 'POST', '/api/admin/network/key', { token: admin3 });
    const netKey1 = r.json.key;
    check('network key generated', r.status === 201 && netKey1.startsWith('lb_'));
    r = await req(hubBase, 'GET', '/v1/models', { token: netKey1 });
    check('network key works on /v1', r.status === 200);
    r = await req(hubBase, 'POST', '/api/admin/network/key', { token: admin3 });
    const netKey2 = r.json.key;
    r = await req(hubBase, 'GET', '/v1/models', { token: netKey1 });
    check('regenerated network key revokes old', r.status === 401 || r.status === 403);
    r = await req(hubBase, 'PUT', '/api/admin/settings', { token: admin3,
      body: { requireApiKey: false } });
    r = await req(hubBase, 'GET', '/v1/models');
    check('keyless loopback allowed when require off', r.status === 200);
    await req(hubBase, 'PUT', '/api/admin/settings', { token: admin3,
      body: { requireApiKey: true, networkAccess: false, bindAddress: '127.0.0.1', remoteWebInterface: false } });

    // 13. dashboard served, no external assets
    const dash = await fetch(`${hubBase}/`);
    const dashText = await dash.text();
    check('dashboard served', dash.status === 200 && dashText.includes('Creator Hub'));
    check('dashboard has no external CDN assets', !/src="https?:|href="https?:/.test(dashText));
    check('v0.2 dashboard sections present', ['Overview','Providers','Load Balancer','Employees &amp; Agents','Usage &amp; Logs','Settings','Live request feed'].every((t) => dashText.includes(t)));
    check('v0.3 dashboard sections present', ['Jobs &amp; Agents','Hub Doctor','Alerts','Magnitude (local, free, no key)','Anthropic Claude API','Estimated cost'].every((t) => dashText.includes(t)));
    check('v0.4 license UI present', ['License','Activate license','14-day free trial','licenseBanner'].every((t) => dashText.includes(t)));

    console.log(`\nAll ${passed} checks passed.`);
  } finally {
    hub.kill('SIGTERM');
    mock.close();
    fs.rmSync(dataDir, { recursive: true, force: true });
  }
}

main().catch((err) => { console.error(err); process.exit(1); });
