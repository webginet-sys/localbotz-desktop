'use strict';
/*
 * Creator Hub v0.4 core — official-API-only local AI hub.
 * Zero dependencies; Node.js >= 18 (global fetch). Tested on Node 24.
 *
 * Employees/agents use hub keys against POST /v1/chat/completions.
 * Real provider API keys are entered by the admin in the dashboard,
 * encrypted at rest (AES-256-GCM), and never returned by any API.
 */
const http = require('node:http');
const os = require('node:os');
const fs = require('node:fs');
const path = require('node:path');
const { Store } = require('./src/store');
const {
  loadMasterKey, encryptSecret, decryptSecret,
  hashPassword, verifyPassword, sha256Hex, randomToken, newId,
} = require('./src/cryptoUtil');
const { licenseState, verifyLicenseKey, deviceFingerprint } = require('./src/license');
const { normalizeUsage, estimateUsage, aggregateUsage } = require('./src/usageStats');
const {
  MASK_KINDS, MASK_MODES, normalizeMaskingSettings, createMasker, maskText,
  maskDeep, restoreDeep, restoreText, createStreamRestorer, createSseRestorer,
  maskingLogEntries,
} = require('./src/masking');
const {
  PROVIDER_PRESETS, providerPreset, isLocalProviderType, isAnthropicStyleType,
  providerPresetsList, parseModelsResponse,
  validateRoutingGroup, resolveRoutes, modelAllowedForKey,
  cleanAliases, cleanAliasGroups, validateProfile, applyProfileToState,
  buildQuotaAggregates,
} = require('./src/gateway');

const PORT = Number(process.env.PORT || 8787);
const HOST = process.env.HOST || '127.0.0.1';
const DATA_DIR = process.env.CREATOR_HUB_DATA_DIR || path.join(__dirname, 'data');
const SESSION_TTL_MS = 12 * 60 * 60 * 1000;

// ---- LocalBotz merged mode -------------------------------------------
// When the LocalBotz desktop shell spawns this hub it sets
// CREATOR_HUB_MERGED=1 plus a random per-launch CREATOR_HUB_LOCAL_TOKEN.
// In merged mode the LocalBotz VPS plan (Free/Pro/Team) is the product
// license: the standalone Creator Hub trial/license does NOT gate the
// API (no double-gating), and plan limits below replace hub tiers.
// The desktop pushes the current plan via POST /api/admin/plan
// (local-token or admin auth) after license load/heartbeat; until then
// the last pushed plan (persisted) or CREATOR_HUB_PLAN env applies,
// defaulting to "free". Standalone mode (env unset) is unchanged.
const MERGED = process.env.CREATOR_HUB_MERGED === '1';
const LOCAL_TOKEN = process.env.CREATOR_HUB_LOCAL_TOKEN || '';
const PLAN_LIMITS = {
  // seats = enabled hub keys (incl. the LocalBotz app key).
  free: { label: 'Free', seats: 2, cloudProviders: false, mcp: false, employeeKeys: false, videoKit: false },
  pro: { label: 'Pro', seats: 10, cloudProviders: true, mcp: true, employeeKeys: false, videoKit: false },
  team: { label: 'Team', seats: 50, cloudProviders: true, mcp: true, employeeKeys: true, videoKit: true },
};
function mergedPlan() {
  const plan = (store.state.mergedPlan || process.env.CREATOR_HUB_PLAN || 'free').toLowerCase();
  return PLAN_LIMITS[plan] ? plan : 'free';
}

// Provider presets (phase 2A): official API endpoints + local runtimes
// only. Legacy type "custom" still works (= custom-openai).
const PROVIDER_DEFAULTS = Object.fromEntries(
  Object.values(PROVIDER_PRESETS).map((preset) => [preset.type, preset.baseUrl]),
);
PROVIDER_DEFAULTS.custom = '';
const ROLES = ['admin', 'coder', 'video', 'office'];

const store = new Store(DATA_DIR);
// Network settings (Settings > Network): the hub binds loopback unless
// network access is on. HOST env (explicit deployment override) wins;
// the desktop shell no longer forces HOST, so the saved setting applies
// on next launch. Changing it therefore needs an app restart.
function networkSettings() {
  const st = store.state.settings || {};
  return {
    networkAccess: Boolean(st.networkAccess),
    bindAddress: typeof st.bindAddress === 'string' && st.bindAddress ? st.bindAddress : '127.0.0.1',
    requireApiKey: st.requireApiKey !== false,
    remoteWebInterface: Boolean(st.remoteWebInterface),
  };
}
// Memory limit (Settings > General): the hub only stores this
// value — it loads no local models itself. Enforcement is in the
// sidecar's LocalBotz Engine, which refuses to load a model whose
// estimated size exceeds the cap (applied live, no restart).
// Labelled here so nobody reads the stored setting as hub-enforced.
function memoryLimitInfo() {
  const gb = Number((store.state.settings || {}).memoryLimitGb) || 0;
  return {
    memoryLimitGb: gb,
    enforcedBy: 'LocalBotz Engine (sidecar) on local model load',
    hubEnforced: false,
    note: gb > 0
      ? `Local models estimated over ${gb} GB are refused at load.`
      : 'No RAM cap set for local models (0 = no limit).',
  };
}
function effectiveHost() {
  if (process.env.HOST) return process.env.HOST;
  const n = networkSettings();
  return n.networkAccess ? n.bindAddress : '127.0.0.1';
}
function lanAddresses() {
  const out = [];
  for (const [name, addrs] of Object.entries(os.networkInterfaces())) {
    for (const a of addrs || []) {
      if (a.family === 'IPv4' && !a.internal) out.push({ name, address: a.address });
    }
  }
  return out;
}
function isLoopback(req) {
  const ip = String(req.socket.remoteAddress || '');
  return ip === '127.0.0.1' || ip === '::1' || ip === '::ffff:127.0.0.1';
}
// When "Require API key" is off, keyless calls are accepted from this
// machine only; LAN callers always need a hub key.
function findHubKeyOrLocal(req) {
  const key = findHubKey(req);
  if (key) return key;
  if (!bearerToken(req) && !networkSettings().requireApiKey && isLoopback(req)) {
    return { id: 'local-no-key', name: 'This computer (no key)', role: 'admin',
      enabled: true, expiresAt: null, monthlyRequestBudget: 0, allowedAliases: [] };
  }
  return null;
}
const masterKey = loadMasterKey(DATA_DIR);
const sessions = new Map(); // tokenHash -> { expiresAt }

// 14-day trial starts on first run (existing installs start it on upgrade).
if (!store.state.trialStartedAt) {
  store.state.trialStartedAt = new Date().toISOString();
  store.save();
}
function currentLicense() {
  if (!MERGED) return licenseState(store.state);
  const plan = mergedPlan();
  const limits = PLAN_LIMITS[plan];
  return {
    status: 'merged', merged: true, plan, tier: plan,
    tierLabel: `LocalBotz ${limits.label}`, seats: limits.seats,
    seatsUsed: store.state.hubKeys.filter((k) => k.enabled).length,
    videoKit: limits.videoKit, apiAllowed: true,
    cloudProviders: limits.cloudProviders, mcp: limits.mcp,
    employeeKeys: limits.employeeKeys,
    trialDaysLeft: null, licenseProblem: null,
    deviceFingerprint: deviceFingerprint(),
  };
}
function licenseGateError() {
  const lic = currentLicense();
  if (lic.apiAllowed) return null;
  return {
    status: 402, code: 'license_expired',
    message: lic.licenseProblem
      || 'Creator Hub trial/license has ended. The admin can activate a license in the dashboard (Settings → License). Your data is untouched.',
  };
}

// ---------- helpers ----------
function sendJson(res, status, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(status, {
    'Content-Type': 'application/json',
    'Content-Length': Buffer.byteLength(body),
    'X-Content-Type-Options': 'nosniff',
  });
  res.end(body);
}

function sendError(res, status, code, message) {
  sendJson(res, status, { error: { code, message, type: 'creator_hub_error' } });
}

function readJsonBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let size = 0;
    req.on('data', (c) => {
      size += c.length;
      if (size > 4 * 1024 * 1024) { reject(new Error('Body too large')); req.destroy(); return; }
      chunks.push(c);
    });
    req.on('end', () => {
      const text = Buffer.concat(chunks).toString('utf8');
      if (!text) return resolve({});
      try { resolve(JSON.parse(text)); } catch { reject(new Error('Invalid JSON body')); }
    });
    req.on('error', reject);
  });
}

function bearerToken(req) {
  const h = req.headers.authorization || '';
  return h.startsWith('Bearer ') ? h.slice(7).trim() : '';
}

function isAdmin(req) {
  const token = bearerToken(req);
  if (!token) return false;
  // Merged mode: the desktop shell's per-launch local token is admin.
  // It never leaves this machine (env of the two local sidecars +
  // Tauri command to the local frontend).
  if (MERGED && LOCAL_TOKEN && token === LOCAL_TOKEN) return true;
  const session = sessions.get(sha256Hex(token));
  if (!session) return false;
  if (session.expiresAt < Date.now()) { sessions.delete(sha256Hex(token)); return false; }
  return true;
}

function findHubKey(req) {
  const token = bearerToken(req);
  if (!token) return null;
  const hash = sha256Hex(token);
  return store.state.hubKeys.find((k) => k.keyHash === hash) || null;
}

function publicProvider(p) {
  return {
    id: p.id, name: p.name, type: p.type, baseUrl: p.baseUrl,
    hasApiKey: Boolean(p.apiKeyEnc), enabled: p.enabled,
    createdAt: p.createdAt, health: p.health,
    priceInputPer1M: Number(p.priceInputPer1M || 0),
    priceOutputPer1M: Number(p.priceOutputPer1M || 0),
    monthlyRequestBudget: Number(p.monthlyRequestBudget || 0),
    monthlyCostBudgetUsd: Number(p.monthlyCostBudgetUsd || 0),
  };
}

function validPrice(v) {
  const n = Number(v || 0);
  return Number.isFinite(n) && n >= 0 ? n : null;
}

// Estimated cost only — from admin-entered prices (USD per 1M tokens).
// Returns null when prices are not set or the provider returned no usage.
function estimateCostUsd(provider, usage) {
  if (!provider || !usage) return null;
  if (isLocalProviderType(provider.type)) return 0; // local inference: no token cost
  const inPrice = Number(provider.priceInputPer1M || 0);
  const outPrice = Number(provider.priceOutputPer1M || 0);
  if (!inPrice && !outPrice) return null;
  const input = usage.prompt_tokens ?? usage.input_tokens ?? 0;
  const output = usage.completion_tokens ?? usage.output_tokens ?? 0;
  return (input * inPrice + output * outPrice) / 1e6;
}

function recordUsage(entry, provider) {
  const usage = normalizeUsage(entry.usage);
  store.addUsage({
    ...entry,
    usage,
    usageEstimated: Boolean(entry.usageEstimated && usage),
    providerId: provider ? provider.id : null,
    estimatedCostUsd: estimateCostUsd(provider, usage),
  });
}

// Text of the prompt, for token estimation when a provider reports
// no usage (labeled estimated in the log, never presented as exact).
function promptText(body) {
  return (body.messages || []).map((m) => textFromContent(m.content)).join('\n');
}

function publicHubKey(k) {
  return {
    id: k.id, name: k.name, role: k.role, prefix: k.prefix,
    monthlyRequestBudget: k.monthlyRequestBudget,
    allowedAliases: k.allowedAliases, enabled: k.enabled,
    expiresAt: k.expiresAt, createdAt: k.createdAt,
    requestsThisMonth: requestsThisMonth(k.id),
    requestsRemaining: k.monthlyRequestBudget
      ? Math.max(0, k.monthlyRequestBudget - requestsThisMonth(k.id)) : null,
    budgetResetAt: budgetResetAt(),
  };
}

function monthKey(d = new Date()) {
  return `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}`;
}

function requestsThisMonth(hubKeyId) {
  const mk = monthKey();
  return store.state.usage.filter(
    (u) => u.hubKeyId === hubKeyId && u.timestamp.startsWith(mk) && u.status >= 200 && u.status < 300,
  ).length;
}

function budgetResetAt() {
  const d = new Date();
  return new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1)).toISOString();
}
function providerMonthUsage(providerId) {
  const mk = monthKey();
  const rows = store.state.usage.filter(
    (u) => u.providerId === providerId && String(u.timestamp || '').startsWith(mk)
      && u.status >= 200 && u.status < 300);
  return {
    requests: rows.length,
    tokens: rows.reduce((sum, u) => sum + ((u.usage && u.usage.total_tokens) || 0), 0),
    errors: store.state.usage.filter(
      (u) => u.providerId === providerId && String(u.timestamp || '').startsWith(mk) && u.status >= 400).length,
    estimatedCostUsd: Math.round(rows.reduce((sum, u) => sum + (u.estimatedCostUsd || 0), 0) * 1e6) / 1e6,
  };
}
function providerBudget(provider) {
  const month = providerMonthUsage(provider.id);
  const reqBudget = Number(provider.monthlyRequestBudget || 0);
  const costBudget = Number(provider.monthlyCostBudgetUsd || 0);
  return {
    month,
    monthlyRequestBudget: reqBudget,
    monthlyCostBudgetUsd: costBudget,
    requestsRemaining: reqBudget ? Math.max(0, reqBudget - month.requests) : null,
    costRemainingUsd: costBudget ? Math.max(0, Math.round((costBudget - month.estimatedCostUsd) * 1e6) / 1e6) : null,
    resetAt: budgetResetAt(),
    exceeded: Boolean((reqBudget && month.requests >= reqBudget)
      || (costBudget && month.estimatedCostUsd >= costBudget)),
  };
}

function providerHeaders(provider) {
  const headers = { 'Content-Type': 'application/json', 'X-Creator-Hub': '1' };
  if (isAnthropicStyleType(provider.type)) {
    // Official Anthropic Messages API auth (not Bearer).
    if (provider.apiKeyEnc) headers['x-api-key'] = decryptSecret(masterKey, provider.apiKeyEnc);
    headers['anthropic-version'] = '2023-06-01';
    return headers;
  }
  if (provider.apiKeyEnc) {
    headers.Authorization = `Bearer ${decryptSecret(masterKey, provider.apiKeyEnc)}`;
  }
  if (provider.type === 'openrouter') {
    headers['X-Title'] = 'Creator Hub';
  }
  return headers;
}

function anthropicMessagesUrl(provider) {
  const base = provider.baseUrl.replace(/\/$/, '');
  return base.endsWith('/v1') ? `${base}/messages` : `${base}/v1/messages`;
}

function textFromContent(content) {
  if (typeof content === 'string') return content;
  if (Array.isArray(content)) {
    return content
      .filter((part) => part && (part.type === 'text' || typeof part.text === 'string'))
      .map((part) => part.text || '')
      .join('');
  }
  return content == null ? '' : String(content);
}

// OpenAI-style chat body -> Anthropic Messages API body.
function toAnthropicBody(body, model) {
  const system = (body.messages || [])
    .filter((m) => m.role === 'system' || m.role === 'developer')
    .map((m) => textFromContent(m.content))
    .filter(Boolean)
    .join('\n\n');
  const messages = (body.messages || [])
    .filter((m) => m.role === 'user' || m.role === 'assistant')
    .map((m) => ({ role: m.role, content: textFromContent(m.content) }));
  const out = {
    model,
    max_tokens: Number(body.max_tokens || body.max_completion_tokens || 1024),
    messages: messages.length ? messages : [{ role: 'user', content: '' }],
    stream: Boolean(body.stream),
  };
  if (system) out.system = system;
  if (body.temperature !== undefined) out.temperature = body.temperature;
  if (body.top_p !== undefined) out.top_p = body.top_p;
  if (body.stop) out.stop_sequences = Array.isArray(body.stop) ? body.stop : [body.stop];
  return out;
}

// Anthropic Messages response -> OpenAI-style chat completion.
function fromAnthropicResponse(data, alias) {
  const text = Array.isArray(data.content)
    ? data.content.filter((b) => b && b.type === 'text').map((b) => b.text || '').join('')
    : '';
  const finish = { end_turn: 'stop', stop_sequence: 'stop', max_tokens: 'length', tool_use: 'tool_calls' }[data.stop_reason] || 'stop';
  const input = (data.usage && data.usage.input_tokens) || 0;
  const output = (data.usage && data.usage.output_tokens) || 0;
  return {
    id: data.id || `chatcmpl-${Date.now()}`,
    object: 'chat.completion',
    created: Math.floor(Date.now() / 1000),
    model: alias,
    choices: [{ index: 0, message: { role: 'assistant', content: text }, finish_reason: finish }],
    usage: { prompt_tokens: input, completion_tokens: output, total_tokens: input + output, cached_tokens: (data.usage && data.usage.cache_read_input_tokens) || 0 },
  };
}

function markProviderHealth(provider, ok, errorMessage) {
  provider.health = provider.health || {};
  provider.health.status = ok ? 'ok' : 'error';
  provider.health.lastCheckedAt = new Date().toISOString();
  provider.health.lastError = ok ? null : (errorMessage || 'unknown error');
  if (!ok) {
    const secs = Number(store.state.settings.cooldownSeconds ?? 60);
    provider.health.cooldownUntil = new Date(Date.now() + secs * 1000).toISOString();
  } else {
    provider.health.cooldownUntil = null;
  }
}

// ---------- hub-key validation ----------
function hubKeyError(hubKey) {
  if (!hubKey) return { status: 401, code: 'invalid_hub_key', message: 'Missing or invalid hub key.' };
  if (!hubKey.enabled) return { status: 403, code: 'hub_key_disabled', message: 'This hub key is disabled. Ask your admin to re-enable it.' };
  if (hubKey.expiresAt && new Date(hubKey.expiresAt).getTime() < Date.now()) {
    return { status: 403, code: 'hub_key_expired', message: 'This hub key has expired. Ask your admin for a new one.' };
  }
  return null;
}

function aliasAccessError(hubKey, alias, { countPendingJobs = false } = {}) {
  // Peek only: round-robin cursor advances in executeChat, not here.
  const resolved = resolveRoutes(store.state, alias);
  if (!modelAllowedForKey(hubKey, resolved)) {
    return { status: 403, code: 'alias_not_allowed', message: `Hub key "${hubKey.name}" is not allowed to use model "${alias}".` };
  }
  if (hubKey.monthlyRequestBudget > 0) {
    let used = requestsThisMonth(hubKey.id);
    if (countPendingJobs) {
      used += store.state.jobs.filter(
        (j) => j.hubKeyId === hubKey.id && (j.status === 'queued' || j.status === 'running'),
      ).length;
    }
    if (used >= hubKey.monthlyRequestBudget) {
      return { status: 429, code: 'hub_budget_exceeded', message: `Monthly request budget (${hubKey.monthlyRequestBudget}) reached for "${hubKey.name}". Ask your admin to raise it.` };
    }
  }
  if (!resolved.routes || resolved.routes.length === 0) {
    return { status: 404, code: 'unknown_alias', message: `No routes configured for model "${alias}". Admin: add a provider route or routing group for it in the dashboard.` };
  }
  return null;
}

// Translate an Anthropic SSE stream into OpenAI-style chunks on res.
// Returns { usage, ttftMs, text } — ttftMs = time to first content token.
async function pipeAnthropicStream(upstream, res, alias, startedAt = Date.now(), restorer = null) {
  let inputTokens = 0;
  let outputTokens = 0;
  let cachedTokens = 0;
  let ttftMs = null;
  let text = '';
  const chunk = (delta, finishReason) => {
    res.write(`data: ${JSON.stringify({
      id: 'chatcmpl-anthropic', object: 'chat.completion.chunk',
      created: Math.floor(Date.now() / 1000), model: alias,
      choices: [{ index: 0, delta, finish_reason: finishReason || null }],
    })}\n\n`);
  };
  chunk({ role: 'assistant', content: '' });
  const reader = upstream.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  const handleEvent = (raw) => {
    const line = raw.split('\n').find((l) => l.startsWith('data:'));
    if (!line) return;
    let ev;
    try { ev = JSON.parse(line.slice(5).trim()); } catch { return; }
    if (ev.type === 'message_start' && ev.message && ev.message.usage) {
      inputTokens = ev.message.usage.input_tokens || 0;
      cachedTokens = ev.message.usage.cache_read_input_tokens || 0;
    } else if (ev.type === 'content_block_delta' && ev.delta && ev.delta.type === 'text_delta') {
      if (ttftMs === null && ev.delta.text) ttftMs = Date.now() - startedAt;
      const piece = restorer ? restorer.push(ev.delta.text || '') : (ev.delta.text || '');
      text += piece;
      if (piece) chunk({ content: piece });
    } else if (ev.type === 'message_delta') {
      if (ev.usage) outputTokens = ev.usage.output_tokens || outputTokens;
      const finish = { end_turn: 'stop', stop_sequence: 'stop', max_tokens: 'length' }[ev.delta && ev.delta.stop_reason];
      if (finish) chunk({}, finish);
    }
  };
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.indexOf('\n\n')) >= 0) {
        handleEvent(buffer.slice(0, idx));
        buffer = buffer.slice(idx + 2);
      }
    }
    if (buffer.trim()) handleEvent(buffer);
  } catch { /* client or upstream dropped */ }
  if (restorer) {
    const tail = restorer.flush();
    if (tail) { text += tail; chunk({ content: tail }); }
  }
  res.write('data: [DONE]\n\n');
  res.end();
  return { usage: { prompt_tokens: inputTokens, completion_tokens: outputTokens, total_tokens: inputTokens + outputTokens, cached_tokens: cachedTokens }, ttftMs, text };
}

// ---------- chat completions with failover ----------
// Returns { status, json?, text?, contentType?, providerName?, model?, streamed? }.
// When streamRes is given and the upstream streams, the response is written
// directly to streamRes and streamed=true is returned.
async function executeChat(hubKey, body, { streamRes = null, checkBudget = true } = {}) {
  const started = Date.now();
  const alias = body.model;
  const accessErr = aliasAccessError(hubKey, alias);
  if (accessErr && (checkBudget || accessErr.code !== 'hub_budget_exceeded')) {
    return { status: accessErr.status, json: { error: { code: accessErr.code, message: accessErr.message, type: 'creator_hub_error' } } };
  }
  // Resolve alias / alias-group / "group:<id>" to ordered routes.
  // Round-robin cursor advances once per request and is persisted.
  const resolved = resolveRoutes(store.state, alias, { advanceRoundRobin: true });
  const routes = resolved.routes;
  if (resolved.group && resolved.nextCursor !== null) {
    resolved.group.cursor = resolved.nextCursor;
    store.save();
  }
  // Privacy masking (phase 2A): mask a copy of the messages before
  // any provider sees them; restore placeholders in the reply.
  // Fail-closed: masking enabled + masking error = refuse, no call.
  let masker = null;
  let effectiveBody = body;
  const maskingSettings = store.state.settings && store.state.settings.masking;
  if (maskingSettings && maskingSettings.enabled) {
    try {
      masker = createMasker(maskingSettings);
      effectiveBody = { ...body, messages: maskDeep(body.messages || [], masker) };
    } catch (err) {
      return { status: 500, json: { error: { code: 'masking_failed', message: `Privacy masking failed, request refused without calling a provider: ${err.message}`, type: 'creator_hub_error' } } };
    }
    if (masker.found.length) {
      store.state.maskingLog = (store.state.maskingLog || [])
        .concat(maskingLogEntries(masker.found, { alias, hubKeyName: hubKey.name }))
        .slice(-200);
      store.save();
    }
    if (masker.blocked.length) {
      const kinds = masker.blocked;
      return { status: 400, json: { error: { code: 'privacy_blocked', message: `Request blocked by privacy masking: it contains ${kinds.join(', ')} (block mode). Remove it and retry.`, kinds, type: 'creator_hub_error' } } };
    }
    if (masker.map.size === 0) masker = null; // nothing to restore
  }
  const now = Date.now();
  const attempts = [];
  let lastError = null;
  let failedAttempts = 0;

  for (const route of routes) {
    const provider = store.state.providers.find((p) => p.id === route.providerId);
    if (!provider || !provider.enabled) {
      attempts.push({ provider: route.providerId, model: route.model, result: 'skipped (missing/disabled)' });
      failedAttempts += 1;
      continue;
    }
    if (providerBudget(provider).exceeded) {
      attempts.push({ provider: provider.name, model: route.model, result: 'skipped (monthly budget reached)' });
      failedAttempts += 1;
      continue;
    }
    const cooldownUntil = provider.health && provider.health.cooldownUntil
      ? new Date(provider.health.cooldownUntil).getTime() : 0;
    if (cooldownUntil > now) {
      attempts.push({ provider: provider.name, model: route.model, result: 'skipped (cooldown)' });
      failedAttempts += 1;
      continue;
    }

    const isAnthropic = isAnthropicStyleType(provider.type);
    const url = isAnthropic
      ? anthropicMessagesUrl(provider)
      : `${provider.baseUrl.replace(/\/$/, '')}/chat/completions`;
    const upstreamBody = isAnthropic
      ? toAnthropicBody(effectiveBody, route.model)
      : { ...effectiveBody, model: route.model };
    let upstream;
    try {
      upstream = await fetch(url, {
        method: 'POST',
        headers: providerHeaders(provider),
        body: JSON.stringify(upstreamBody),
      });
    } catch (err) {
      lastError = `${provider.name}: network error (${err.cause ? err.cause.code || err.message : err.message})`;
      attempts.push({ provider: provider.name, model: route.model, result: lastError });
      markProviderHealth(provider, false, lastError);
      failedAttempts += 1;
      store.save();
      continue;
    }

    if (upstream.status === 429 || upstream.status >= 500) {
      const text = await upstream.text().catch(() => '');
      lastError = `${provider.name}: HTTP ${upstream.status} ${text.slice(0, 200)}`;
      attempts.push({ provider: provider.name, model: route.model, result: lastError });
      markProviderHealth(provider, false, lastError);
      failedAttempts += 1;
      store.save();
      continue; // failover to next route
    }

    markProviderHealth(provider, upstream.ok, upstream.ok ? null : `HTTP ${upstream.status}`);
    if (!upstream.ok) provider.health.cooldownUntil = null; // client errors don't cool down
    store.save();
    const latencyMs = Date.now() - started;
    const baseUsage = {
      timestamp: new Date().toISOString(), hubKeyId: hubKey.id, hubKeyName: hubKey.name,
      alias, provider: provider.name, model: route.model, status: upstream.status,
      latencyMs, failover: failedAttempts > 0, failedAttempts,
    };

    if (body.stream && upstream.ok && upstream.body && streamRes) {
      streamRes.writeHead(upstream.status, {
        'Content-Type': 'text/event-stream',
        'Cache-Control': 'no-cache',
        'X-Creator-Hub-Provider': provider.name,
        'X-Creator-Hub-Model': route.model,
      });
      let usage = null;
      let ttftMs = null;
      let streamedText = '';
      if (isAnthropic) {
        const captured = await pipeAnthropicStream(upstream, streamRes, alias, started,
          masker ? createStreamRestorer(masker.map) : null);
        usage = captured.usage;
        ttftMs = captured.ttftMs;
        streamedText = captured.text;
      } else {
        // Pass chunks through untouched, but tap the stream for
        // TTFT, any usage chunk, and content (for estimation).
        const reader = upstream.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        const tap = (raw) => {
          for (const line of raw.split('\n')) {
            if (!line.startsWith('data:')) continue;
            const payload = line.slice(5).trim();
            if (!payload || payload === '[DONE]') continue;
            let ev;
            try { ev = JSON.parse(payload); } catch { continue; }
            if (ev.usage) usage = ev.usage;
            const delta = ev.choices && ev.choices[0] && ev.choices[0].delta;
            const piece = delta && typeof delta.content === 'string' ? delta.content : '';
            if (piece) {
              if (ttftMs === null) ttftMs = Date.now() - started;
              streamedText += piece;
            }
          }
        };
        // With placeholders to restore, SSE events are rewritten
        // (split placeholders buffered per delta stream); otherwise
        // bytes pass through untouched exactly as before.
        const sseRestorer = masker ? createSseRestorer(masker.map) : null;
        try {
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            const textChunk = decoder.decode(value, { stream: true });
            if (sseRestorer) {
              const rewritten = sseRestorer.push(textChunk);
              if (rewritten) streamRes.write(rewritten);
            } else {
              streamRes.write(Buffer.from(value));
            }
            buffer += textChunk;
            let idx;
            while ((idx = buffer.indexOf('\n\n')) >= 0) {
              tap(buffer.slice(0, idx));
              buffer = buffer.slice(idx + 2);
            }
          }
          if (buffer.trim()) tap(buffer);
          if (sseRestorer) {
            const tail = sseRestorer.flush();
            if (tail) streamRes.write(tail);
          }
        } catch { /* client or upstream dropped */ }
        streamRes.end();
        if (masker) streamedText = restoreText(streamedText, masker.map);
      }
      const usageEstimated = !normalizeUsage(usage);
      if (usageEstimated) usage = estimateUsage(promptText(effectiveBody), streamedText);
      recordUsage({
        ...baseUsage, streamed: true, usage, usageEstimated,
        ttftMs, durationMs: Date.now() - started,
      }, provider);
      return { status: upstream.status, streamed: true, providerName: provider.name, model: route.model };
    }

    const text = await upstream.text();
    let parsed = null;
    try { parsed = JSON.parse(text); } catch { /* pass raw */ }

    if (isAnthropic) {
      if (upstream.ok && parsed) {
        const converted = masker
          ? restoreDeep(fromAnthropicResponse(parsed, alias), masker.map)
          : fromAnthropicResponse(parsed, alias);
        recordUsage({ ...baseUsage, streamed: false, usage: converted.usage, durationMs: Date.now() - started }, provider);
        return { status: 200, json: converted, providerName: provider.name, model: route.model };
      }
      const rawMessage = (parsed && parsed.error && parsed.error.message) || text.slice(0, 300) || `HTTP ${upstream.status}`;
      const message = masker ? restoreText(rawMessage, masker.map) : rawMessage;
      recordUsage({ ...baseUsage, streamed: false, usage: null }, provider);
      return {
        status: upstream.status,
        json: { error: { code: 'provider_error', message: `${provider.name}: ${message}`, type: 'creator_hub_error' } },
        providerName: provider.name, model: route.model,
      };
    }

    let usage = parsed && parsed.usage ? parsed.usage : null;
    let usageEstimated = false;
    if (upstream.ok && !normalizeUsage(usage)) {
      const content = parsed && parsed.choices && parsed.choices[0]
        && parsed.choices[0].message ? textFromContent(parsed.choices[0].message.content) : '';
      usage = estimateUsage(promptText(effectiveBody), content);
      usageEstimated = Boolean(usage);
    }
    recordUsage({
      ...baseUsage, streamed: false, usage, usageEstimated,
      durationMs: Date.now() - started,
    }, provider);
    // Restore placeholders in content + tool-call arguments.
    let outText = text;
    let outJson = parsed;
    if (masker) {
      if (parsed) {
        outJson = restoreDeep(parsed, masker.map);
        outText = JSON.stringify(outJson);
      } else {
        outText = restoreText(text, masker.map);
      }
    }
    return {
      status: upstream.status,
      text: outText,
      json: outJson,
      contentType: upstream.headers.get('content-type') || 'application/json',
      providerName: provider.name,
      model: route.model,
    };
  }

  recordUsage({
    timestamp: new Date().toISOString(), hubKeyId: hubKey.id, hubKeyName: hubKey.name,
    alias, provider: null, model: null, status: 502,
    latencyMs: Date.now() - started, streamed: Boolean(body.stream), usage: null,
    error: lastError || 'all routes skipped', failover: false, failedAttempts,
  }, null);
  return {
    status: 502,
    json: { error: { code: 'all_routes_failed', message: `All routes for alias "${alias}" failed or are cooling down. Attempts: ${JSON.stringify(attempts)}`, type: 'creator_hub_error' } },
  };
}

async function handleChatCompletions(req, res) {
  const hubKey = findHubKeyOrLocal(req);
  const keyErr = hubKeyError(hubKey);
  if (keyErr) return sendError(res, keyErr.status, keyErr.code, keyErr.message);
  let body;
  try { body = await readJsonBody(req); } catch (e) { return sendError(res, 400, 'bad_request', e.message); }
  if (!body.model || !Array.isArray(body.messages)) {
    return sendError(res, 400, 'bad_request', 'Body must include "model" (a hub alias) and "messages".');
  }
  const result = await executeChat(hubKey, body, { streamRes: body.stream ? res : null });
  if (result.streamed) return;
  const headers = {};
  if (result.providerName) headers['X-Creator-Hub-Provider'] = result.providerName;
  if (result.model) headers['X-Creator-Hub-Model'] = result.model;
  if (result.text !== undefined && result.text !== null) {
    res.writeHead(result.status, { 'Content-Type': result.contentType || 'application/json', ...headers });
    return res.end(result.text);
  }
  const payload = JSON.stringify(result.json || {});
  res.writeHead(result.status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(payload), ...headers });
  return res.end(payload);
}

// ---------- embeddings (Agent Memory semantic search) ----------
// OpenAI-compatible POST /v1/embeddings. Model may be the
// hub-embedding alias (Service model > Memory embedding model),
// any alias with routes, or a direct "<providerId>:<model>".
// Anthropic-style providers have no embeddings API — honest error,
// failover continues to the next route.
async function handleEmbeddings(req, res) {
  const hubKey = findHubKeyOrLocal(req);
  const keyErr = hubKeyError(hubKey);
  if (keyErr) return sendError(res, keyErr.status, keyErr.code, keyErr.message);
  let body;
  try { body = await readJsonBody(req); } catch (e) { return sendError(res, 400, 'bad_request', e.message); }
  const inputs = Array.isArray(body.input) ? body.input
    : (typeof body.input === 'string' ? [body.input] : []);
  if (!body.model || !inputs.length || inputs.some((t) => typeof t !== 'string')) {
    return sendError(res, 400, 'bad_request',
      'Body must include "model" (hub-embedding, an alias, or "<providerId>:<model>") and "input" (string or string array).');
  }
  const accessErr = aliasAccessError(hubKey, body.model);
  if (accessErr) return sendError(res, accessErr.status, accessErr.code, accessErr.message);
  const { routes } = resolveRoutes(store.state, body.model, { advanceRoundRobin: true });
  const started = Date.now();
  let lastError = 'No embedding route available.';
  for (const route of routes) {
    const provider = store.state.providers.find((p) => p.id === route.providerId);
    if (!provider || !provider.enabled) { lastError = `${route.providerId}: missing/disabled`; continue; }
    if (isAnthropicStyleType(provider.type)) {
      lastError = `${provider.name}: Anthropic-style providers have no embeddings API. Pick an OpenAI-compatible or local embedding model in Settings > Service model.`;
      continue;
    }
    if (providerBudget(provider).exceeded) { lastError = `${provider.name}: monthly budget reached`; continue; }
    try {
      const upstream = await fetch(`${provider.baseUrl.replace(/\/$/, '')}/embeddings`, {
        method: 'POST',
        headers: providerHeaders(provider),
        body: JSON.stringify({ model: route.model, input: inputs }),
      });
      const text = await upstream.text();
      if (!upstream.ok) {
        lastError = `${provider.name}: HTTP ${upstream.status} ${text.slice(0, 200)}`;
        if (upstream.status === 429 || upstream.status >= 500) continue;
        return sendError(res, upstream.status, 'embedding_failed', lastError);
      }
      let json = null;
      try { json = JSON.parse(text); } catch { /* handled below */ }
      const data = json && Array.isArray(json.data) ? json.data : null;
      if (!data || data.length !== inputs.length
          || data.some((d) => !Array.isArray(d.embedding) || !d.embedding.length)) {
        lastError = `${provider.name}: embeddings response had no usable vectors.`;
        continue;
      }
      markProviderHealth(provider, true, null);
      recordUsage({
        timestamp: new Date().toISOString(), hubKeyId: hubKey.id,
        hubKeyName: hubKey.name, alias: body.model,
        provider: provider.name, model: route.model,
        status: 200, latencyMs: Date.now() - started,
        failover: false, failedAttempts: 0, streamed: false,
        usage: json.usage || null,
      }, provider);
      store.save();
      return sendJson(res, 200, {
        object: 'list',
        data: data.map((d, i) => ({
          object: 'embedding',
          index: Number.isInteger(d.index) ? d.index : i,
          embedding: d.embedding,
        })),
        model: route.model,
        usage: json.usage || { prompt_tokens: 0, total_tokens: 0 },
      });
    } catch (err) {
      lastError = `${provider.name}: network error (${err.cause ? err.cause.code || err.message : err.message})`;
      markProviderHealth(provider, false, lastError);
      store.save();
      continue;
    }
  }
  return sendError(res, 502, 'embedding_failed',
    `Embeddings unavailable for "${body.model}": ${lastError}`);
}

// ---------- persistent job queue (resource queue: one at a time) ----------
function publicJob(job) {
  const stallMs = Number(store.state.settings.jobStallMinutes || 10) * 60000;
  const stalled = job.status === 'running' && job.startedAt
    && (Date.now() - new Date(job.startedAt).getTime() > stallMs);
  return {
    id: job.id, status: job.status, stalled,
    hubKeyName: job.hubKeyName, alias: job.alias, priority: job.priority,
    attempts: job.attempts, createdAt: job.createdAt, startedAt: job.startedAt,
    finishedAt: job.finishedAt, durationMs: job.durationMs,
    provider: job.provider || null, model: job.model || null,
    result: job.result || null, error: job.error || null,
  };
}

let jobWorkerActive = false;
async function processJobs() {
  if (jobWorkerActive) return;
  jobWorkerActive = true;
  try {
    for (;;) {
      if (!currentLicense().apiAllowed) break; // paused until a license is activated; jobs stay queued
      const queued = store.state.jobs
        .filter((j) => j.status === 'queued')
        .sort((a, b) => (b.priority - a.priority) || (a.createdAt < b.createdAt ? -1 : 1));
      if (!queued.length) break;
      const job = queued[0];
      const hubKey = store.state.hubKeys.find((k) => k.id === job.hubKeyId);
      job.status = 'running';
      job.startedAt = new Date().toISOString();
      job.attempts += 1;
      store.save();
      const started = Date.now();
      let result;
      if (!hubKey || hubKeyError(hubKey)) {
        result = { status: 403, json: { error: { message: 'Hub key missing/disabled/expired.' } } };
      } else {
        // Budget was checked at submit time (counting pending jobs).
        result = await executeChat(hubKey, { model: job.alias, messages: job.messages }, { checkBudget: false });
      }
      job.durationMs = Date.now() - started;
      job.provider = result.providerName || null;
      job.model = result.model || null;
      if (result.status >= 200 && result.status < 300) {
        job.status = 'done';
        job.result = result.json || null;
        job.error = null;
        job.finishedAt = new Date().toISOString();
      } else if (job.attempts < 2) {
        // Retry once.
        job.status = 'queued';
        job.startedAt = null;
        job.error = `attempt ${job.attempts} failed (HTTP ${result.status}); retrying`;
        store.save();
        const retryMs = Number(process.env.CREATOR_HUB_JOB_RETRY_MS ?? 250);
        if (retryMs > 0) await new Promise((r) => setTimeout(r, retryMs));
        continue;
      } else {
        job.status = 'failed';
        job.error = (result.json && result.json.error && result.json.error.message) || `HTTP ${result.status}`;
        job.finishedAt = new Date().toISOString();
      }
      store.save();
    }
  } finally {
    jobWorkerActive = false;
  }
}

function recoverJobsOnBoot() {
  let recovered = 0;
  for (const job of store.state.jobs) {
    if (job.status === 'running') {
      job.status = 'queued';
      job.startedAt = null;
      job.error = 'recovered after restart; re-queued';
      recovered += 1;
    }
  }
  if (recovered) store.save();
  return recovered;
}

async function handleJobs(req, res, url) {
  const hubKey = findHubKeyOrLocal(req);
  const keyErr = hubKeyError(hubKey);
  if (keyErr) return sendError(res, keyErr.status, keyErr.code, keyErr.message);

  if (url.pathname === '/v1/jobs' && req.method === 'POST') {
    let body;
    try { body = await readJsonBody(req); } catch (e) { return sendError(res, 400, 'bad_request', e.message); }
    const alias = body.alias || body.model;
    if (!alias || !Array.isArray(body.messages)) {
      return sendError(res, 400, 'bad_request', 'Body must include "alias" and "messages".');
    }
    const accessErr = aliasAccessError(hubKey, alias, { countPendingJobs: true });
    if (accessErr) return sendError(res, accessErr.status, accessErr.code, accessErr.message);
    const job = {
      id: newId('job'), hubKeyId: hubKey.id, hubKeyName: hubKey.name,
      alias, messages: body.messages,
      priority: Math.max(-10, Math.min(10, Math.round(Number(body.priority || 0)) || 0)),
      status: 'queued', attempts: 0,
      createdAt: new Date().toISOString(), startedAt: null, finishedAt: null,
      durationMs: null, provider: null, model: null, result: null, error: null,
    };
    store.state.jobs.push(job);
    if (store.state.jobs.length > 500) store.state.jobs = store.state.jobs.slice(-500);
    store.save();
    processJobs().catch((e) => console.error('job worker', e));
    return sendJson(res, 202, { job: publicJob(job) });
  }

  if (url.pathname === '/v1/jobs' && req.method === 'GET') {
    const mine = store.state.jobs.filter((j) => j.hubKeyId === hubKey.id).slice(-50).reverse();
    return sendJson(res, 200, { jobs: mine.map(publicJob) });
  }

  const m = url.pathname.match(/^\/v1\/jobs\/([^/]+)$/);
  if (m && req.method === 'GET') {
    const job = store.state.jobs.find((j) => j.id === m[1] && j.hubKeyId === hubKey.id);
    if (!job) return sendError(res, 404, 'not_found', 'Job not found.');
    return sendJson(res, 200, { job: publicJob(job) });
  }

  return sendError(res, 404, 'not_found', 'Unknown jobs endpoint.');
}

// ---------- Hub Doctor ----------
function runDoctor() {
  const issues = [];
  const add = (severity, code, title, detail, fix) => issues.push({ severity, code, title, detail, fix });
  const now = Date.now();

  if (store.state.providers.length === 0) {
    add('error', 'no_providers', 'No providers configured',
      'The hub has no provider accounts yet, so no request can be served.',
      'Providers section: add an official API key (free Gemini API key or local Ollama to start).');
  } else if (!store.state.providers.some((p) => p.enabled)) {
    add('error', 'no_enabled_providers', 'All providers are disabled',
      'Every provider entry is switched off.',
      'Providers section: enable at least one provider.');
  }

  for (const p of store.state.providers) {
    const h = p.health || {};
    if (h.cooldownUntil && new Date(h.cooldownUntil).getTime() > now) {
      add('warning', 'provider_cooldown', `Provider "${p.name}" is cooling down`,
        `It failed recently (${h.lastError || 'unknown error'}) and is skipped until ${h.cooldownUntil}.`,
        'Wait for the cooldown, or Test the provider in the Providers section; check its API key/quota with the provider.');
    } else if (h.status === 'error') {
      add('warning', 'provider_error', `Provider "${p.name}" last request failed`,
        h.lastError || 'Unknown error.',
        'Test the provider; if it keeps failing, check the API key and billing/quota on the provider website.');
    }
    if (p.enabled && !isLocalProviderType(p.type) && !Number(p.priceInputPer1M || 0) && !Number(p.priceOutputPer1M || 0)) {
      add('info', 'provider_no_prices', `No prices set for "${p.name}"`,
        'Estimated cost for this provider will show as $0 / unknown.',
        'Optional: set USD per 1M input/output tokens on the provider card (Prices button).');
    }
  }

  for (const group of store.state.routingGroups || []) {
    if (!group.members || group.members.length === 0) {
      add('warning', 'group_no_members', `Routing group "${group.name}" has no members`,
        'Aliases assigned to it (and group: requests) will fail until members are added.',
        'Routing groups section: add at least one provider + model member (two = failover).');
    }
  }
  for (const [alias, routes] of Object.entries(store.state.aliases)) {
    if (store.state.aliasGroups && store.state.aliasGroups[alias]) continue; // group assignment serves this alias
    if (!routes || routes.length === 0) {
      add('warning', 'alias_no_routes', `Alias "${alias}" has no routes`,
        'Employees asking for this model will get an error.',
        `Load Balancer section: add a provider route for ${alias} (two routes = automatic failover).`);
      continue;
    }
    for (const r of routes) {
      const p = store.state.providers.find((x) => x.id === r.providerId);
      if (!p) {
        add('error', 'route_provider_missing', `Alias "${alias}" points at a deleted provider`,
          `Route model "${r.model}" references a provider that no longer exists.`,
          'Load Balancer section: remove that route or re-add the provider.');
      } else if (!p.enabled) {
        add('warning', 'route_provider_disabled', `Alias "${alias}" routes to disabled provider "${p.name}"`,
          'That route will be skipped until the provider is re-enabled.',
          'Enable the provider or remove the route.');
      }
    }
    if (routes.length === 1) {
      add('info', 'alias_single_route', `Alias "${alias}" has only one route`,
        'No fallback if that provider is rate-limited or down.',
        'Add a second route (another provider entry/model) for automatic failover.');
    }
  }

  if (store.state.hubKeys.length === 0) {
    add('warning', 'no_hub_keys', 'No employee/agent hub keys yet',
      'Nobody can connect to the hub yet.',
      'Employees & Agents section: create one hub key per employee or agent.');
  }
  for (const k of store.state.hubKeys) {
    if (k.enabled && k.monthlyRequestBudget > 0) {
      const used = requestsThisMonth(k.id);
      const pct = Math.round((used / k.monthlyRequestBudget) * 100);
      if (pct >= 85) {
        add(pct >= 100 ? 'error' : 'warning', 'budget_almost_used',
          `"${k.name}" has used ${pct}% of the monthly budget`,
          `${used} of ${k.monthlyRequestBudget} requests this month.`,
          'Raise the budget in Employees & Agents, or let it reset next month.');
      }
    }
    if (k.enabled && k.expiresAt && new Date(k.expiresAt).getTime() < now) {
      add('warning', 'hub_key_expired', `Hub key "${k.name}" has expired`,
        `It expired at ${k.expiresAt} and requests are being rejected.`,
        'Create a fresh key for this employee/agent.');
    }
  }

  const failedJobs = store.state.jobs.filter((j) => j.status === 'failed');
  if (failedJobs.length) {
    add('warning', 'job_failures', `${failedJobs.length} job(s) failed`,
      `Latest: ${failedJobs[failedJobs.length - 1].error || 'unknown error'}`,
      'Jobs & Agents section: check the failed job, its alias routes and provider health, then resubmit.');
  }
  const stalledJobs = store.state.jobs.map(publicJob).filter((j) => j.stalled);
  if (stalledJobs.length) {
    add('error', 'jobs_stalled', `${stalledJobs.length} job(s) look stalled`,
      `Running longer than ${store.state.settings.jobStallMinutes || 10} minutes.`,
      'Check provider health; restarting the hub safely re-queues interrupted jobs.');
  }

  const lic = currentLicense();
  if (lic.status === 'grace') {
    add('warning', 'license_grace', `License expired — ${lic.graceDaysLeft} grace day(s) left`,
      'Offline grace period (7 days after expiry). After that the hub goes read-only and the API pauses.',
      'Settings → License: activate a renewed license key.');
  } else if (lic.status === 'expired') {
    add('error', 'license_expired', 'Read-only mode: trial/license has ended — hub API is paused',
      lic.licenseProblem || 'The 14-day trial is over and no active license is installed. Dashboard and data still work.',
      'Settings → License: paste a license key to reactivate the hub API.');
  } else if (lic.status === 'trial' && lic.trialDaysLeft <= 3) {
    add('warning', 'trial_ending', `Trial ends in ${lic.trialDaysLeft} day(s)`,
      'After the trial, the hub API pauses until a license is activated. Data is never deleted.',
      'Settings → License: activate a Solo/Office/Creator Pro license key.');
  }
  if (lic.seatsUsed > lic.seats) {
    add('warning', 'seats_over_limit', `${lic.seatsUsed} enabled hub keys exceed the ${lic.seats}-seat ${lic.tierLabel} limit`,
      'Existing keys keep working (grandfathered), but new keys cannot be created or re-enabled until the count drops.',
      'Disable unused hub keys, or upgrade the license tier/seats.');
  }

  if (process.env.CREATOR_HUB_MASTER_KEY) {
    add('info', 'master_key_env', 'Master key comes from environment variable',
      'CREATOR_HUB_MASTER_KEY is set; no keyfile is used.',
      'Keep that variable secret and backed up — without it provider keys cannot be decrypted.');
  } else {
    const keyPath = path.join(DATA_DIR, 'master.key');
    try {
      const mode = fs.statSync(keyPath).mode;
      if (mode & 0o077) {
        add('warning', 'master_key_perms', 'Master keyfile permissions are too open',
          `${keyPath} is readable by other users on this machine.`,
          'Restrict it to the hub user only (chmod 600 on Linux/macOS; on Windows limit the data folder ACLs).');
      } else {
        add('info', 'master_key_file', 'Master key is a local keyfile',
          'Provider keys are encrypted with a keyfile in the data folder (0600 where supported).',
          'Back up the data folder and keyfile together. The packaged desktop build will bind this to Windows DPAPI / OS keychain.');
      }
    } catch {
      add('info', 'master_key_file', 'Master keyfile not found yet',
        'It is created on first start in the data folder.',
        'Back up the data folder once the hub is set up.');
    }
  }

  const counts = {
    error: issues.filter((i) => i.severity === 'error').length,
    warning: issues.filter((i) => i.severity === 'warning').length,
    info: issues.filter((i) => i.severity === 'info').length,
  };
  return { ok: counts.error === 0 && counts.warning === 0, counts, issues, generatedAt: new Date().toISOString() };
}

// ---------- admin API ----------
async function handleAdmin(req, res, url) {
  const p = url.pathname;

  if (p === '/api/admin/status' && req.method === 'GET') {
    const lic = currentLicense();
    return sendJson(res, 200, {
      setupRequired: !store.state.admin,
      providers: store.state.providers.length,
      hubKeys: store.state.hubKeys.length,
      aliases: Object.keys(store.state.aliases),
      merged: MERGED,
      license: { status: lic.status, tier: lic.tier, plan: lic.plan || null, trialDaysLeft: lic.trialDaysLeft, apiAllowed: lic.apiAllowed, seats: lic.seats, seatsUsed: lic.seatsUsed, cloudProviders: lic.cloudProviders, mcp: lic.mcp, employeeKeys: lic.employeeKeys },
    });
  }

  if (p === '/api/admin/setup' && req.method === 'POST') {
    if (store.state.admin) return sendError(res, 409, 'already_setup', 'Admin password is already set. Log in instead.');
    const body = await readJsonBody(req).catch(() => ({}));
    if (!body.password || String(body.password).length < 8) {
      return sendError(res, 400, 'weak_password', 'Admin password must be at least 8 characters.');
    }
    store.state.admin = { passwordHash: hashPassword(String(body.password)), createdAt: new Date().toISOString() };
    store.save();
    return sendJson(res, 201, { ok: true });
  }

  if (p === '/api/admin/login' && req.method === 'POST') {
    if (!store.state.admin) return sendError(res, 409, 'setup_required', 'Run first-time setup first.');
    const body = await readJsonBody(req).catch(() => ({}));
    if (!verifyPassword(String(body.password || ''), store.state.admin.passwordHash)) {
      return sendError(res, 401, 'invalid_password', 'Incorrect admin password.');
    }
    const token = randomToken(32);
    sessions.set(sha256Hex(token), { expiresAt: Date.now() + SESSION_TTL_MS });
    return sendJson(res, 200, { ok: true, token });
  }

  if (!isAdmin(req)) return sendError(res, 401, 'admin_auth_required', 'Admin login required.');

  if (p === '/api/admin/plan' && req.method === 'POST') {
    if (!MERGED) return sendError(res, 404, 'not_merged', 'Plan push is only available in LocalBotz merged mode.');
    const body = await readJsonBody(req).catch(() => ({}));
    const plan = String(body.plan || '').toLowerCase();
    if (!PLAN_LIMITS[plan]) return sendError(res, 400, 'bad_plan', 'plan must be free, pro or team.');
    store.state.mergedPlan = plan;
    store.save();
    return sendJson(res, 200, { ok: true, license: currentLicense() });
  }

  if (p === '/api/admin/logout' && req.method === 'POST') {
    sessions.delete(sha256Hex(bearerToken(req)));
    return sendJson(res, 200, { ok: true });
  }

  if (p === '/api/admin/providers' && req.method === 'GET') {
    return sendJson(res, 200, { providers: store.state.providers.map(publicProvider) });
  }

  if (p === '/api/admin/providers' && req.method === 'POST') {
    const body = await readJsonBody(req).catch(() => ({}));
    const type = PROVIDER_DEFAULTS.hasOwnProperty(body.type) ? body.type : 'custom';
    const preset = providerPreset(type);
    const baseUrl = String(body.baseUrl || PROVIDER_DEFAULTS[type] || '').replace(/\/$/, '');
    if (!body.name || !baseUrl) return sendError(res, 400, 'bad_request', 'Provider needs a name and a base URL.');
    if (preset && preset.keyRequired && !body.apiKey) {
      return sendError(res, 400, 'bad_request', `${preset.label} needs an official API key. Local providers (Ollama, LM Studio, Magnitude, LocalBotz Engine) and custom endpoints may omit it.`);
    }
    if (MERGED && !currentLicense().cloudProviders && !isLocalProviderType(type)) {
      return sendError(res, 403, 'plan_limit', 'Cloud providers need LocalBotz Pro or Team. Free includes local providers (Ollama, LM Studio, Magnitude, LocalBotz Engine). Upgrade in LocalBotz, or add a local provider.');
    }
    const priceInputPer1M = validPrice(body.priceInputPer1M);
    const priceOutputPer1M = validPrice(body.priceOutputPer1M);
    if (priceInputPer1M === null || priceOutputPer1M === null) {
      return sendError(res, 400, 'bad_request', 'Prices must be numbers >= 0 (USD per 1M tokens).');
    }
    const provider = {
      id: newId('prov'), name: String(body.name), type, baseUrl,
      apiKeyEnc: body.apiKey ? encryptSecret(masterKey, String(body.apiKey)) : null,
      priceInputPer1M, priceOutputPer1M,
      monthlyRequestBudget: Math.max(0, Math.round(Number(body.monthlyRequestBudget || 0)) || 0),
      monthlyCostBudgetUsd: Math.max(0, Number(body.monthlyCostBudgetUsd || 0) || 0),
      enabled: body.enabled !== false,
      createdAt: new Date().toISOString(),
      health: { status: 'unknown', lastCheckedAt: null, lastError: null, cooldownUntil: null },
    };
    store.state.providers.push(provider);
    store.save();
    return sendJson(res, 201, { provider: publicProvider(provider) });
  }

  const provMatch = p.match(/^\/api\/admin\/providers\/([^/]+)(\/test|\/models)?$/);
  if (provMatch) {
    const provider = store.state.providers.find((x) => x.id === provMatch[1]);
    if (!provider) return sendError(res, 404, 'not_found', 'Provider not found.');
    if (provMatch[2] === '/test' && req.method === 'POST') {
      try {
        const modelsUrl = isAnthropicStyleType(provider.type)
          ? `${provider.baseUrl.replace(/\/$/, '').replace(/\/v1$/, '')}/v1/models`
          : `${provider.baseUrl.replace(/\/$/, '')}/models`;
        const r = await fetch(modelsUrl, { headers: providerHeaders(provider) });
        const ok = r.ok;
        markProviderHealth(provider, ok, ok ? null : `HTTP ${r.status}`);
        if (ok) provider.health.cooldownUntil = null;
        store.save();
        return sendJson(res, 200, { ok, status: r.status, provider: publicProvider(provider) });
      } catch (err) {
        markProviderHealth(provider, false, err.message);
        store.save();
        return sendJson(res, 200, { ok: false, error: err.message, provider: publicProvider(provider) });
      }
    }
    if (provMatch[2] === '/models' && req.method === 'GET') {
      // Live model list from the provider's official API, using the
      // stored key server-side. The key itself is never returned.
      const modelsUrl = isAnthropicStyleType(provider.type)
        ? `${provider.baseUrl.replace(/\/$/, '').replace(/\/v1$/, '')}/v1/models`
        : `${provider.baseUrl.replace(/\/$/, '')}/models`;
      try {
        const r = await fetch(modelsUrl, {
          headers: providerHeaders(provider),
          signal: AbortSignal.timeout(10000),
        });
        const text = await r.text();
        if (!r.ok) {
          return sendError(res, 502, 'provider_models_failed',
            `${provider.name}: model list request failed (HTTP ${r.status}). ${text.slice(0, 200)}`);
        }
        let json = null;
        try { json = JSON.parse(text); } catch { /* handled below */ }
        const models = parseModelsResponse(json);
        if (!models.length) {
          return sendError(res, 502, 'provider_models_failed',
            `${provider.name}: provider returned no model list. Type a model id manually instead.`);
        }
        return sendJson(res, 200, { providerId: provider.id, models });
      } catch (err) {
        return sendError(res, 502, 'provider_models_failed',
          `${provider.name}: could not reach the provider to list models (${err.message}).`);
      }
    }
    if (req.method === 'PATCH' && !provMatch[2]) {
      const body = await readJsonBody(req).catch(() => ({}));
      if (body.name) provider.name = String(body.name);
      if (body.baseUrl) provider.baseUrl = String(body.baseUrl).replace(/\/$/, '');
      if (typeof body.enabled === 'boolean') provider.enabled = body.enabled;
      if (body.apiKey) provider.apiKeyEnc = encryptSecret(masterKey, String(body.apiKey));
      if (body.priceInputPer1M !== undefined) {
        const v = validPrice(body.priceInputPer1M);
        if (v === null) return sendError(res, 400, 'bad_request', 'priceInputPer1M must be a number >= 0.');
        provider.priceInputPer1M = v;
      }
      if (body.priceOutputPer1M !== undefined) {
        const v = validPrice(body.priceOutputPer1M);
        if (v === null) return sendError(res, 400, 'bad_request', 'priceOutputPer1M must be a number >= 0.');
        provider.priceOutputPer1M = v;
      }
      if (body.monthlyRequestBudget !== undefined) {
        provider.monthlyRequestBudget = Math.max(0, Math.round(Number(body.monthlyRequestBudget || 0)) || 0);
      }
      if (body.monthlyCostBudgetUsd !== undefined) {
        provider.monthlyCostBudgetUsd = Math.max(0, Number(body.monthlyCostBudgetUsd || 0) || 0);
      }
      store.save();
      return sendJson(res, 200, { provider: publicProvider(provider) });
    }
    if (req.method === 'DELETE' && !provMatch[2]) {
      store.state.providers = store.state.providers.filter((x) => x.id !== provider.id);
      for (const alias of Object.keys(store.state.aliases)) {
        store.state.aliases[alias] = store.state.aliases[alias].filter((r) => r.providerId !== provider.id);
      }
      for (const group of store.state.routingGroups || []) {
        group.members = (group.members || []).filter((m) => m.providerId !== provider.id);
      }
      store.save();
      return sendJson(res, 200, { ok: true });
    }
  }

  if (p === '/api/admin/hub-keys' && req.method === 'GET') {
    return sendJson(res, 200, { hubKeys: store.state.hubKeys.map(publicHubKey) });
  }

  if (p === '/api/admin/hub-keys' && req.method === 'POST') {
    const body = await readJsonBody(req).catch(() => ({}));
    if (!body.name) return sendError(res, 400, 'bad_request', 'Hub key needs a name (employee or agent).');
    const lic = currentLicense();
    if (lic.seatsUsed >= lic.seats) {
      return sendError(res, 403, 'seat_limit_reached',
        `Seat limit reached: ${lic.seatsUsed}/${lic.seats} enabled hub keys on the ${lic.tierLabel} ${lic.status === 'trial' ? 'trial' : 'license'}. Disable an unused key or upgrade the license (Settings → License).`);
    }
    const role = ROLES.includes(body.role) ? body.role : 'office';
    if (MERGED && role !== 'admin' && !currentLicense().employeeKeys) {
      return sendError(res, 403, 'plan_limit', 'Employee/agent hub keys need LocalBotz Team. Pro includes cloud providers and MCP for your own app key.');
    }
    const plain = `ch_${randomToken(24)}`;
    const hubKey = {
      id: newId('key'), name: String(body.name), role,
      keyHash: sha256Hex(plain), prefix: plain.slice(0, 10),
      monthlyRequestBudget: Math.max(0, Number(body.monthlyRequestBudget || 0)),
      allowedAliases: Array.isArray(body.allowedAliases) ? body.allowedAliases.map(String) : [],
      enabled: true,
      expiresAt: body.expiresAt || null,
      createdAt: new Date().toISOString(),
    };
    store.state.hubKeys.push(hubKey);
    store.save();
    // Plaintext key is returned exactly once, here. Only its hash is stored.
    return sendJson(res, 201, { hubKey: publicHubKey(hubKey), key: plain });
  }

  const keyMatch = p.match(/^\/api\/admin\/hub-keys\/([^/]+)$/);
  if (keyMatch) {
    const hubKey = store.state.hubKeys.find((x) => x.id === keyMatch[1]);
    if (!hubKey) return sendError(res, 404, 'not_found', 'Hub key not found.');
    if (req.method === 'PATCH') {
      const body = await readJsonBody(req).catch(() => ({}));
      if (typeof body.enabled === 'boolean') {
        if (body.enabled && !hubKey.enabled) {
          const lic = currentLicense();
          if (lic.seatsUsed >= lic.seats) {
            return sendError(res, 403, 'seat_limit_reached',
              `Seat limit reached: ${lic.seatsUsed}/${lic.seats} enabled hub keys on the ${lic.tierLabel} ${lic.status === 'trial' ? 'trial' : 'license'}. Disable another key first or upgrade the license.`);
          }
        }
        hubKey.enabled = body.enabled;
      }
      if (body.monthlyRequestBudget !== undefined) hubKey.monthlyRequestBudget = Math.max(0, Number(body.monthlyRequestBudget || 0));
      if (Array.isArray(body.allowedAliases)) hubKey.allowedAliases = body.allowedAliases.map(String);
      if (body.expiresAt !== undefined) hubKey.expiresAt = body.expiresAt;
      if (body.name) hubKey.name = String(body.name);
      if (ROLES.includes(body.role)) hubKey.role = body.role;
      store.save();
      return sendJson(res, 200, { hubKey: publicHubKey(hubKey) });
    }
    if (req.method === 'DELETE') {
      store.state.hubKeys = store.state.hubKeys.filter((x) => x.id !== hubKey.id);
      store.save();
      return sendJson(res, 200, { ok: true });
    }
  }

  if (p === '/api/admin/aliases' && req.method === 'GET') {
    return sendJson(res, 200, { aliases: store.state.aliases });
  }

  if (p === '/api/admin/aliases' && req.method === 'PUT') {
    const body = await readJsonBody(req).catch(() => ({}));
    if (!body.aliases || typeof body.aliases !== 'object') {
      return sendError(res, 400, 'bad_request', 'Send { aliases: { "hub-cheap": [{providerId, model}], ... } }');
    }
    store.state.aliases = cleanAliases(body.aliases);
    // Manual alias edit: routing no longer matches the active profile.
    store.state.activeProfileId = null;
    store.save();
    return sendJson(res, 200, { aliases: store.state.aliases, activeProfileId: null });
  }

  if (p === '/api/admin/settings' && req.method === 'GET') {
    return sendJson(res, 200, { settings: store.state.settings,
      memoryLimit: memoryLimitInfo(),
      network: { ...networkSettings(), listeningHost: effectiveHost(),
        port: PORT, lanAddresses: lanAddresses(),
        networkKey: (() => { const k = store.state.hubKeys.find((x) => x.name === 'Network access' && x.enabled);
          return k ? { exists: true, prefix: k.prefix } : { exists: false, prefix: null }; })() } });
  }
  if (p === '/api/admin/network/key' && req.method === 'POST') {
    // Regenerate the LAN API key: old network keys are disabled, the
    // new plaintext is returned once (desktop stores it in its secret
    // store for display/copy; the hub keeps only the hash).
    for (const k of store.state.hubKeys) {
      if (k.name === 'Network access') k.enabled = false;
    }
    const plain = `lb_${randomToken(24)}`;
    const hubKey = { id: newId('key'), name: 'Network access', role: 'admin',
      keyHash: sha256Hex(plain), prefix: plain.slice(0, 10),
      monthlyRequestBudget: 0, allowedAliases: [], enabled: true,
      expiresAt: null, createdAt: new Date().toISOString() };
    store.state.hubKeys.push(hubKey);
    store.save();
    return sendJson(res, 201, { key: plain, prefix: hubKey.prefix });
  }

  if (p === '/api/admin/settings' && req.method === 'PUT') {
    const body = await readJsonBody(req).catch(() => ({}));
    if (body.cooldownSeconds !== undefined) {
      const secs = Number(body.cooldownSeconds);
      if (!Number.isFinite(secs) || secs < 0 || secs > 3600) {
        return sendError(res, 400, 'bad_request', 'cooldownSeconds must be between 0 and 3600.');
      }
      store.state.settings.cooldownSeconds = Math.round(secs);
    }
    if (body.unloadIdleMinutes !== undefined) {
      const mins = Number(body.unloadIdleMinutes);
      if (!Number.isFinite(mins) || mins < 0 || mins > 1440) {
        return sendError(res, 400, 'bad_request', 'unloadIdleMinutes must be between 0 (never) and 1440.');
      }
      store.state.settings.unloadIdleMinutes = Math.round(mins);
    }
    if (body.memoryLimitGb !== undefined) {
      const gb = Number(body.memoryLimitGb);
      if (!Number.isFinite(gb) || gb < 0 || gb > 1024) {
        return sendError(res, 400, 'bad_request', 'memoryLimitGb must be between 0 (no limit) and 1024.');
      }
      store.state.settings.memoryLimitGb = gb;
    }
    if (body.jobStallMinutes !== undefined) {
      const mins = Number(body.jobStallMinutes);
      if (!Number.isFinite(mins) || mins <= 0 || mins > 1440) {
        return sendError(res, 400, 'bad_request', 'jobStallMinutes must be > 0 and <= 1440.');
      }
      store.state.settings.jobStallMinutes = mins;
    }
    if (body.networkAccess !== undefined) store.state.settings.networkAccess = Boolean(body.networkAccess);
    if (body.bindAddress !== undefined) {
      const addr = String(body.bindAddress);
      const ok = addr === '0.0.0.0' || addr === '127.0.0.1' ||
        lanAddresses().some((a) => a.address === addr);
      if (!ok) return sendError(res, 400, 'bad_request', 'bindAddress must be 127.0.0.1, 0.0.0.0 (all interfaces), or one of this machine\'s LAN addresses.');
      store.state.settings.bindAddress = addr;
    }
    if (body.requireApiKey !== undefined) store.state.settings.requireApiKey = Boolean(body.requireApiKey);
    if (body.remoteWebInterface !== undefined) store.state.settings.remoteWebInterface = Boolean(body.remoteWebInterface);
    store.save();
    const n = networkSettings();
    const wanted = n.networkAccess ? n.bindAddress : '127.0.0.1';
    return sendJson(res, 200, { settings: store.state.settings,
      memoryLimit: memoryLimitInfo(),
      restartRequired: !process.env.HOST && wanted !== effectiveHost() });
  }

  if (p === '/api/admin/usage/analytics' && req.method === 'GET') {
    // Usage screen: range=today|all, model=<model id> (optional).
    // Heatmap/streak always cover the past 365 days.
    const range = url.searchParams.get('range') === 'today' ? 'today' : 'all';
    const model = url.searchParams.get('model') || null;
    return sendJson(res, 200, aggregateUsage(store.state.usage, { range, model }));
  }

  if (p === '/api/admin/usage' && req.method === 'GET') {
    const usage = store.state.usage;
    const mk = monthKey();
    const today = new Date().toISOString().slice(0, 10);
    const thisMonth = usage.filter((u) => u.timestamp.startsWith(mk));
    const todayRows = usage.filter((u) => u.timestamp.startsWith(today));
    const tokensOf = (rows) => rows.reduce((s, u) => s + ((u.usage && u.usage.total_tokens) || 0), 0);
    const perKey = {};
    const perProvider = {};
    const costOf = (rows) => Math.round(rows.reduce((sum, u) => sum + (u.estimatedCostUsd || 0), 0) * 1e6) / 1e6;
    for (const u of thisMonth) {
      perKey[u.hubKeyName] = perKey[u.hubKeyName] || { requests: 0, tokens: 0, errors: 0, estimatedCostUsd: 0 };
      perKey[u.hubKeyName].requests += 1;
      if (u.usage && u.usage.total_tokens) perKey[u.hubKeyName].tokens += u.usage.total_tokens;
      if (u.status >= 400) perKey[u.hubKeyName].errors += 1;
      perKey[u.hubKeyName].estimatedCostUsd += u.estimatedCostUsd || 0;
      if (u.provider) {
        perProvider[u.provider] = perProvider[u.provider] || { requests: 0, tokens: 0, errors: 0, failovers: 0, estimatedCostUsd: 0 };
        perProvider[u.provider].requests += 1;
        if (u.usage && u.usage.total_tokens) perProvider[u.provider].tokens += u.usage.total_tokens;
        if (u.status >= 400) perProvider[u.provider].errors += 1;
        if (u.failover) perProvider[u.provider].failovers += 1;
        perProvider[u.provider].estimatedCostUsd += u.estimatedCostUsd || 0;
      }
    }
    for (const v of [...Object.values(perKey), ...Object.values(perProvider)]) {
      v.estimatedCostUsd = Math.round(v.estimatedCostUsd * 1e6) / 1e6;
    }
    // Last 14 days (UTC), zero-filled, for the dashboard chart.
    const daily = [];
    for (let i = 13; i >= 0; i -= 1) {
      const d = new Date(Date.now() - i * 86400000).toISOString().slice(0, 10);
      const rows = usage.filter((u) => u.timestamp.startsWith(d));
      daily.push({
        date: d,
        requests: rows.length,
        tokens: tokensOf(rows),
        errors: rows.filter((u) => u.status >= 400).length,
        failovers: rows.filter((u) => u.failover).length,
      });
    }
    return sendJson(res, 200, {
      totals: {
        requestsAllTime: usage.length,
        requestsThisMonth: thisMonth.length,
        requestsToday: todayRows.length,
        tokensThisMonth: tokensOf(thisMonth),
        tokensToday: tokensOf(todayRows),
        errorsThisMonth: thisMonth.filter((u) => u.status >= 400).length,
        failoversThisMonth: thisMonth.filter((u) => u.failover).length,
        failoversToday: todayRows.filter((u) => u.failover).length,
        activeProviders: store.state.providers.filter((x) => x.enabled).length,
        totalProviders: store.state.providers.length,
        activeHubKeys: store.state.hubKeys.filter((x) => x.enabled).length,
        totalHubKeys: store.state.hubKeys.length,
        estimatedCostThisMonthUsd: costOf(thisMonth),
        estimatedCostTodayUsd: costOf(todayRows),
      },
      perKey,
      perProvider,
      daily,
      recent: usage.slice(-50).reverse(),
    });
  }

  if (p === '/api/admin/live' && req.method === 'GET') {
    // One-shot snapshot for the LocalBotz control-room screens: the
    // frontend polls this instead of stitching providers/aliases/
    // hub-keys/usage/jobs/doctor together itself. Admin auth applies
    // (checked above, like every other admin route); provider and
    // hub keys are the public shapes only — secrets never leave.
    const usage = store.state.usage;
    const mk = monthKey();
    const today = new Date().toISOString().slice(0, 10);
    const monthRows = usage.filter((u) => String(u.timestamp || '').startsWith(mk));
    const todayRows = usage.filter((u) => String(u.timestamp || '').startsWith(today));
    const tokensOf = (rows) => rows.reduce((s, u) => s + ((u.usage && u.usage.total_tokens) || 0), 0);
    const costOf = (rows) => Math.round(rows.reduce((sum, u) => sum + (u.estimatedCostUsd || 0), 0) * 1e6) / 1e6;
    const hubKeys = store.state.hubKeys.map((k) => {
      const rows = monthRows.filter((u) => u.hubKeyId === k.id);
      return {
        ...publicHubKey(k),
        month: {
          requests: rows.length,
          tokens: tokensOf(rows),
          errors: rows.filter((u) => u.status >= 400).length,
          estimatedCostUsd: costOf(rows),
        },
      };
    });
    const allJobs = store.state.jobs.map(publicJob);
    return sendJson(res, 200, {
      providers: store.state.providers.map((x) => ({ ...publicProvider(x), budget: providerBudget(x) })),
      aliases: store.state.aliases,
      routingGroups: store.state.routingGroups || [],
      aliasGroups: store.state.aliasGroups || {},
      profiles: store.state.profiles || [],
      activeProfileId: store.state.activeProfileId || null,
      masking: {
        enabled: Boolean(store.state.settings.masking && store.state.settings.masking.enabled),
        logCount: (store.state.maskingLog || []).length,
      },
      hubKeys,
      recent: usage.slice(-50).reverse(),
      jobs: store.state.jobs.slice(-50).reverse().map(publicJob),
      counts: {
        queued: allJobs.filter((j) => j.status === 'queued').length,
        running: allJobs.filter((j) => j.status === 'running').length,
        done: allJobs.filter((j) => j.status === 'done').length,
        failed: allJobs.filter((j) => j.status === 'failed').length,
        stalled: allJobs.filter((j) => j.stalled).length,
      },
      alerts: runDoctor().issues,
      totals: {
        requestsToday: todayRows.length,
        requestsThisMonth: monthRows.length,
        failoversThisMonth: monthRows.filter((u) => u.failover).length,
        errorsThisMonth: monthRows.filter((u) => u.status >= 400).length,
        estimatedCostThisMonthUsd: costOf(monthRows),
        activeProviders: store.state.providers.filter((x) => x.enabled).length,
        activeHubKeys: store.state.hubKeys.filter((x) => x.enabled).length,
      },
    });
  }

  if (p === '/api/admin/jobs' && req.method === 'GET') {
    const jobs = store.state.jobs.slice(-100).reverse().map(publicJob);
    return sendJson(res, 200, {
      jobs,
      counts: {
        queued: jobs.filter((j) => j.status === 'queued').length,
        running: jobs.filter((j) => j.status === 'running').length,
        done: jobs.filter((j) => j.status === 'done').length,
        failed: jobs.filter((j) => j.status === 'failed').length,
        stalled: jobs.filter((j) => j.stalled).length,
      },
    });
  }


  // ---------- phase 2A: privacy masking ----------
  // Admin reads are tolerant of corrupt stored settings so the admin
  // can repair them here; executeChat stays fail-closed on the raw
  // stored settings until they are fixed.
  const currentMasking = () => {
    try { return normalizeMaskingSettings(store.state.settings.masking); }
    catch { return normalizeMaskingSettings({}); }
  };
  if (p === '/api/admin/masking' && req.method === 'GET') {
    return sendJson(res, 200, {
      masking: currentMasking(),
      kinds: MASK_KINDS, modes: MASK_MODES,
      log: (store.state.maskingLog || []).slice().reverse(), // newest first
    });
  }

  if (p === '/api/admin/masking' && req.method === 'PUT') {
    const body = await readJsonBody(req).catch(() => ({}));
    const input = body.masking && typeof body.masking === 'object' ? body.masking : body;
    let next;
    try {
      next = normalizeMaskingSettings(input, currentMasking());
    } catch (e) { return sendError(res, 400, 'bad_request', e.message); }
    store.state.settings.masking = next;
    store.save();
    return sendJson(res, 200, {
      masking: next, kinds: MASK_KINDS, modes: MASK_MODES,
      log: (store.state.maskingLog || []).slice().reverse(),
    });
  }

  if (p === '/api/admin/masking/test' && req.method === 'POST') {
    // Try-it tester: runs detection on supplied text with current
    // settings (or an override in body.masking), forced enabled.
    // Nothing is logged and no provider is called.
    const body = await readJsonBody(req).catch(() => ({}));
    if (typeof body.text !== 'string') {
      return sendError(res, 400, 'bad_request', 'Send { text: "..." } to test masking.');
    }
    let settings;
    try {
      settings = normalizeMaskingSettings(
        { ...(body.masking || {}), enabled: true },
        currentMasking(),
      );
    } catch (e) { return sendError(res, 400, 'bad_request', e.message); }
    const result = maskText(body.text, settings);
    return sendJson(res, 200, {
      masked: result.masked, found: result.found,
      blocked: result.blocked, restored: result.restored,
    });
  }

  // ---------- phase 2A: provider presets ----------
  if (p === '/api/admin/provider-presets' && req.method === 'GET') {
    return sendJson(res, 200, { presets: providerPresetsList() });
  }

  // ---------- phase 2A: routing groups + alias assignment ----------
  if (p === '/api/admin/routing-groups' && req.method === 'GET') {
    return sendJson(res, 200, {
      routingGroups: store.state.routingGroups || [],
      aliasGroups: store.state.aliasGroups || {},
    });
  }

  if (p === '/api/admin/routing-groups' && req.method === 'POST') {
    const body = await readJsonBody(req).catch(() => ({}));
    let clean;
    try { clean = validateRoutingGroup(body); } catch (e) {
      return sendError(res, 400, 'bad_request', e.message);
    }
    const unknown = clean.members.find(
      (m) => !store.state.providers.some((x) => x.id === m.providerId));
    if (unknown) {
      return sendError(res, 400, 'bad_request', `Member provider "${unknown.providerId}" does not exist.`);
    }
    const group = {
      id: newId('group'), ...clean, cursor: 0,
      createdAt: new Date().toISOString(),
    };
    store.state.routingGroups = store.state.routingGroups || [];
    store.state.routingGroups.push(group);
    store.save();
    return sendJson(res, 201, { routingGroup: group });
  }

  const groupMatch = p.match(/^\/api\/admin\/routing-groups\/([^/]+)$/);
  if (groupMatch) {
    const group = (store.state.routingGroups || []).find((g) => g.id === groupMatch[1]);
    if (!group) return sendError(res, 404, 'not_found', 'Routing group not found.');
    if (req.method === 'PUT') {
      const body = await readJsonBody(req).catch(() => ({}));
      let clean;
      try { clean = validateRoutingGroup(body, group); } catch (e) {
        return sendError(res, 400, 'bad_request', e.message);
      }
      const unknown = clean.members.find(
        (m) => !store.state.providers.some((x) => x.id === m.providerId));
      if (unknown) {
        return sendError(res, 400, 'bad_request', `Member provider "${unknown.providerId}" does not exist.`);
      }
      Object.assign(group, clean);
      store.save();
      return sendJson(res, 200, { routingGroup: group });
    }
    if (req.method === 'DELETE') {
      store.state.routingGroups = store.state.routingGroups.filter((g) => g.id !== group.id);
      for (const [alias, groupId] of Object.entries(store.state.aliasGroups || {})) {
        if (groupId === group.id) delete store.state.aliasGroups[alias];
      }
      store.save();
      return sendJson(res, 200, { ok: true });
    }
  }

  if (p === '/api/admin/alias-groups' && req.method === 'PUT') {
    const body = await readJsonBody(req).catch(() => ({}));
    let clean;
    try { clean = cleanAliasGroups(body.aliasGroups || {}); } catch (e) {
      return sendError(res, 400, 'bad_request', e.message);
    }
    for (const groupId of Object.values(clean)) {
      if (groupId && !(store.state.routingGroups || []).some((g) => g.id === groupId)) {
        return sendError(res, 400, 'bad_request', `Routing group "${groupId}" does not exist.`);
      }
    }
    const next = { ...(store.state.aliasGroups || {}) };
    for (const [alias, groupId] of Object.entries(clean)) {
      if (groupId) next[alias] = groupId;
      else delete next[alias];
    }
    store.state.aliasGroups = next;
    // Manual assignment edit: no longer exactly the active profile.
    store.state.activeProfileId = null;
    store.save();
    return sendJson(res, 200, { aliasGroups: store.state.aliasGroups, activeProfileId: null });
  }

  // ---------- phase 2A: profiles ----------
  if (p === '/api/admin/profiles' && req.method === 'GET') {
    return sendJson(res, 200, {
      profiles: store.state.profiles || [],
      activeProfileId: store.state.activeProfileId || null,
    });
  }

  if (p === '/api/admin/profiles' && req.method === 'POST') {
    const body = await readJsonBody(req).catch(() => ({}));
    let clean;
    try { clean = validateProfile(body); } catch (e) {
      return sendError(res, 400, 'bad_request', e.message);
    }
    const profile = {
      id: newId('profile'), ...clean, builtin: false,
      createdAt: new Date().toISOString(),
    };
    store.state.profiles = store.state.profiles || [];
    store.state.profiles.push(profile);
    store.save();
    return sendJson(res, 201, { profile });
  }

  const profileMatch = p.match(/^\/api\/admin\/profiles\/([^/]+)(\/apply)?$/);
  if (profileMatch) {
    const profile = (store.state.profiles || []).find((x) => x.id === profileMatch[1]);
    if (!profile) return sendError(res, 404, 'not_found', 'Profile not found.');
    if (profileMatch[2] === '/apply' && req.method === 'POST') {
      // One save: every agent sees the new routing at once.
      const next = applyProfileToState(store.state, profile);
      store.state.aliases = next.aliases;
      store.state.aliasGroups = next.aliasGroups;
      store.state.activeProfileId = next.activeProfileId;
      store.save();
      return sendJson(res, 200, {
        ok: true, profile,
        activeProfileId: store.state.activeProfileId,
        aliases: store.state.aliases,
        aliasGroups: store.state.aliasGroups,
      });
    }
    if (req.method === 'PUT' && !profileMatch[2]) {
      const body = await readJsonBody(req).catch(() => ({}));
      let clean;
      try { clean = validateProfile(body, profile); } catch (e) {
        return sendError(res, 400, 'bad_request', e.message);
      }
      Object.assign(profile, clean);
      store.save();
      return sendJson(res, 200, { profile });
    }
    if (req.method === 'DELETE' && !profileMatch[2]) {
      store.state.profiles = store.state.profiles.filter((x) => x.id !== profile.id);
      if (store.state.activeProfileId === profile.id) store.state.activeProfileId = null;
      store.save();
      return sendJson(res, 200, { ok: true, activeProfileId: store.state.activeProfileId });
    }
  }

  // ---------- phase 2A: quota ----------
  if (p === '/api/admin/quota' && req.method === 'GET') {
    const aggregates = buildQuotaAggregates(store.state.usage);
    return sendJson(res, 200, {
      providers: store.state.providers.map((x) => ({ ...publicProvider(x), budget: providerBudget(x) })),
      hubKeys: store.state.hubKeys.map((k) => {
        const used = requestsThisMonth(k.id);
        return {
          id: k.id, name: k.name, role: k.role, enabled: k.enabled,
          monthlyRequestBudget: k.monthlyRequestBudget || 0,
          requestsUsed: used,
          requestsRemaining: k.monthlyRequestBudget
            ? Math.max(0, k.monthlyRequestBudget - used) : null,
          resetAt: budgetResetAt(),
          expiresAt: k.expiresAt || null,
        };
      }),
      byModel: aggregates.byModel,
      byAgent: aggregates.byAgent,
      byDay: aggregates.byDay,
    });
  }

  if (p === '/api/admin/license' && req.method === 'GET') {
    return sendJson(res, 200, { license: currentLicense() });
  }

  if (p === '/api/admin/license/activate' && req.method === 'POST') {
    const body = await readJsonBody(req).catch(() => ({}));
    const key = String(body.key || '').trim();
    if (!key) return sendError(res, 400, 'bad_request', 'Paste a license key (CH1.…).');
    const v = verifyLicenseKey(key);
    if (!v.ok) return sendError(res, 400, 'invalid_license', v.error);
    if (v.payload.expiresAt && new Date(v.payload.expiresAt).getTime() <= Date.now()) {
      return sendError(res, 400, 'license_expired', `That license expired on ${v.payload.expiresAt}. Contact Webginet support for a renewed key; your current license/trial is unchanged.`);
    }
    if (v.payload.device && v.payload.device !== deviceFingerprint()) {
      return sendError(res, 400, 'license_device_mismatch', 'That license is bound to a different device. Contact Webginet support to re-issue it for this machine.');
    }
    store.state.license = {
      key,
      activatedAt: new Date().toISOString(),
      deviceFingerprint: deviceFingerprint(),
    };
    store.save();
    processJobs().catch((e) => console.error('job worker', e)); // resume any paused queue
    return sendJson(res, 200, { ok: true, license: currentLicense() });
  }

  if (p === '/api/admin/license/deactivate' && req.method === 'POST') {
    store.state.license = null;
    store.save();
    return sendJson(res, 200, { ok: true, license: currentLicense() });
  }

  if (p === '/api/admin/doctor' && req.method === 'GET') {
    return sendJson(res, 200, runDoctor());
  }

  if (p === '/api/admin/health' && req.method === 'GET') {
    return sendJson(res, 200, {
      ok: true,
      providers: store.state.providers.map((x) => ({ name: x.name, enabled: x.enabled, health: x.health })),
    });
  }

  return sendError(res, 404, 'not_found', 'Unknown admin endpoint.');
}

// ---------- main router ----------
const indexHtml = fs.readFileSync(path.join(__dirname, 'public', 'index.html'));

// The desktop webview origin is http://tauri.localhost on Windows
// (tauri://localhost elsewhere). Without CORS headers for it the
// browser blocks every hub response ("Failed to fetch").
const CORS_ORIGINS = new Set([
  'http://tauri.localhost', 'https://tauri.localhost', 'tauri://localhost',
]);
function allowedCorsOrigin(origin) {
  if (!origin) return null;
  if (CORS_ORIGINS.has(origin)) return origin;
  if (/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(origin)) return origin;
  return null;
}

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, `http://${req.headers.host || 'localhost'}`);
  const corsOrigin = allowedCorsOrigin(req.headers.origin);
  if (corsOrigin) {
    res.setHeader('Access-Control-Allow-Origin', corsOrigin);
    res.setHeader('Access-Control-Allow-Headers', 'Authorization, Content-Type');
    res.setHeader('Access-Control-Allow-Methods', 'GET, POST, PUT, PATCH, DELETE, OPTIONS');
    res.setHeader('Vary', 'Origin');
  }
  if (req.method === 'OPTIONS') { res.writeHead(204); return res.end(); }
  try {
    if (!isLoopback(req) && !networkSettings().remoteWebInterface &&
        (url.pathname === '/' || url.pathname.startsWith('/api/admin/'))) {
      return sendError(res, 403, 'remote_web_disabled',
        'Remote web interface is off. Enable it in LocalBotz Settings > Network to manage the hub from another device.');
    }
    if (url.pathname === '/' && req.method === 'GET') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'X-Content-Type-Options': 'nosniff' });
      return res.end(indexHtml);
    }
    if (url.pathname === '/healthz' || url.pathname === '/health') {
      const lic = currentLicense();
      return sendJson(res, 200, { ok: true, service: 'creator-hub', version: '0.4.0', merged: MERGED, plan: lic.plan || null, license: lic.status });
    }
    if (url.pathname.startsWith('/v1/')) {
      const gate = licenseGateError();
      if (gate) return sendError(res, gate.status, gate.code, gate.message);
    }
    if (url.pathname === '/v1/chat/completions' && req.method === 'POST') {
      return await handleChatCompletions(req, res);
    }
    if (url.pathname === '/v1/embeddings' && req.method === 'POST') {
      return await handleEmbeddings(req, res);
    }
    if (url.pathname === '/v1/jobs' || url.pathname.startsWith('/v1/jobs/')) {
      return await handleJobs(req, res, url);
    }
    if (url.pathname === '/v1/usage' && req.method === 'GET') {
      const hubKey = findHubKeyOrLocal(req);
      const keyErr = hubKeyError(hubKey);
      if (keyErr) return sendError(res, keyErr.status, keyErr.code, keyErr.message);
      const mk = monthKey();
      const mine = store.state.usage.filter((u) => u.hubKeyId === hubKey.id && u.timestamp.startsWith(mk));
      return sendJson(res, 200, {
        hubKey: hubKey.name,
        month: mk,
        requestsThisMonth: requestsThisMonth(hubKey.id),
        monthlyRequestBudget: hubKey.monthlyRequestBudget,
        tokensThisMonth: mine.reduce((sum, u) => sum + ((u.usage && u.usage.total_tokens) || 0), 0),
        estimatedCostThisMonthUsd: Math.round(mine.reduce((sum, u) => sum + (u.estimatedCostUsd || 0), 0) * 1e6) / 1e6,
        recent: mine.slice(-20).reverse(),
      });
    }
    if (url.pathname === '/v1/models' && req.method === 'GET') {
      const hubKey = findHubKeyOrLocal(req);
      if (hubKey && hubKeyError(hubKey)) { const e = hubKeyError(hubKey); return sendError(res, e.status, e.code, e.message); }
      if (!hubKey && !isAdmin(req)) return sendError(res, 401, 'invalid_hub_key', 'Missing or invalid hub key.');
      let aliases = Object.keys(store.state.aliases)
        .concat((store.state.routingGroups || []).map((g) => `group:${g.id}`));
      if (hubKey && hubKey.allowedAliases && hubKey.allowedAliases.length > 0) {
        aliases = aliases.filter((a) => modelAllowedForKey(
          hubKey, resolveRoutes(store.state, a)));
      }
      return sendJson(res, 200, {
        object: 'list',
        data: aliases.map((id) => ({ id, object: 'model', owned_by: 'creator-hub' })),
      });
    }
    if (url.pathname.startsWith('/api/admin/')) return await handleAdmin(req, res, url);
    return sendError(res, 404, 'not_found', 'Not found.');
  } catch (err) {
    console.error(err);
    if (!res.headersSent) return sendError(res, 500, 'internal_error', err.message);
    res.end();
  }
});

if (require.main === module) {
  server.listen(PORT, effectiveHost(), () => {
    const recovered = recoverJobsOnBoot();
    if (recovered) console.log(`Recovered ${recovered} interrupted job(s); re-queued.`);
    processJobs().catch((e) => console.error('job worker', e));
    const addr = server.address();
    console.log(`Creator Hub v0.4 listening on http://${effectiveHost()}:${addr.port}`);
    console.log(`Dashboard: http://127.0.0.1:${addr.port}/  Data dir: ${DATA_DIR}`);
    if (!store.state.admin) console.log('First run: open the dashboard to set the admin password.');
  });
}

module.exports = { server, store, allowedCorsOrigin };
