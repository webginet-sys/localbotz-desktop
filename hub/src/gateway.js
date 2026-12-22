'use strict';
/*
 * Gateway helpers (phase 2A) — original Webginet Team implementation.
 * Provider presets, routing groups (smart / round-robin / cheapest /
 * fastest), alias->group assignment, profiles, and quota aggregation.
 *
 * HARD BOUNDARY: official API keys + local models only. Nothing here
 * pools consumer subscriptions, reads other tools' sign-in files, or
 * fails over between subscription accounts.
 *
 * Pure functions over plain state objects so they can be unit-tested
 * without the HTTP server. server.js owns persistence and auth.
 */

// ---------- provider presets ----------
// apiStyle "anthropic" = Anthropic Messages API (x-api-key header,
// /v1/messages); "openai" = OpenAI-compatible /chat/completions.
// defaultModels are starting suggestions only — the admin can fetch
// the provider's live model list (GET /api/admin/providers/:id/models)
// and route any model id the provider serves.
const PROVIDER_PRESETS = {
  anthropic: {
    type: 'anthropic', label: 'Anthropic (Claude)', baseUrl: 'https://api.anthropic.com',
    apiStyle: 'anthropic', local: false, keyRequired: true,
    docsUrl: 'https://docs.anthropic.com',
    defaultModels: ['claude-sonnet-4-5', 'claude-haiku-4-5'],
  },
  openai: {
    type: 'openai', label: 'OpenAI', baseUrl: 'https://api.openai.com/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://platform.openai.com/docs',
    defaultModels: ['gpt-4o-mini', 'gpt-4o'],
  },
  openrouter: {
    type: 'openrouter', label: 'OpenRouter', baseUrl: 'https://openrouter.ai/api/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://openrouter.ai/docs',
    defaultModels: ['openai/gpt-4o-mini', 'anthropic/claude-sonnet-4.5'],
  },
  gemini: {
    type: 'gemini', label: 'Google Gemini', baseUrl: 'https://generativelanguage.googleapis.com/v1beta/openai',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://ai.google.dev/gemini-api/docs',
    defaultModels: ['gemini-2.0-flash', 'gemini-2.5-pro'],
  },
  deepseek: {
    type: 'deepseek', label: 'DeepSeek', baseUrl: 'https://api.deepseek.com/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://api-docs.deepseek.com',
    defaultModels: ['deepseek-chat', 'deepseek-reasoner'],
  },
  kimi: {
    type: 'kimi', label: 'Kimi (Moonshot AI)', baseUrl: 'https://api.moonshot.ai/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://platform.moonshot.ai/docs',
    defaultModels: ['kimi-k2-0711-preview', 'moonshot-v1-32k'],
  },
  glm: {
    type: 'glm', label: 'GLM (Zhipu AI)', baseUrl: 'https://open.bigmodel.cn/api/paas/v4',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://open.bigmodel.cn/dev/api',
    defaultModels: ['glm-4.5', 'glm-4.5-air'],
  },
  minimax: {
    type: 'minimax', label: 'MiniMax', baseUrl: 'https://api.minimax.io/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://platform.minimax.io/docs',
    defaultModels: ['MiniMax-M1', 'MiniMax-Text-01'],
  },
  qwen: {
    type: 'qwen', label: 'Qwen (Alibaba DashScope)', baseUrl: 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://www.alibabacloud.com/help/en/model-studio',
    defaultModels: ['qwen-plus', 'qwen-turbo'],
  },
  mistral: {
    type: 'mistral', label: 'Mistral AI', baseUrl: 'https://api.mistral.ai/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.mistral.ai',
    defaultModels: ['mistral-small-latest', 'mistral-large-latest'],
  },
  groq: {
    type: 'groq', label: 'Groq', baseUrl: 'https://api.groq.com/openai/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://console.groq.com/docs',
    defaultModels: ['llama-3.3-70b-versatile', 'llama-3.1-8b-instant'],
  },
  together: {
    type: 'together', label: 'Together AI', baseUrl: 'https://api.together.xyz/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.together.ai',
    defaultModels: ['meta-llama/Llama-3.3-70B-Instruct-Turbo'],
  },
  fireworks: {
    type: 'fireworks', label: 'Fireworks AI', baseUrl: 'https://api.fireworks.ai/inference/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.fireworks.ai',
    defaultModels: ['accounts/fireworks/models/llama-v3p3-70b-instruct'],
  },
  siliconflow: {
    type: 'siliconflow', label: 'SiliconFlow', baseUrl: 'https://api.siliconflow.com/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.siliconflow.com',
    defaultModels: ['Qwen/Qwen2.5-7B-Instruct', 'deepseek-ai/DeepSeek-V3'],
  },
  'nvidia-nim': {
    type: 'nvidia-nim', label: 'NVIDIA NIM', baseUrl: 'https://integrate.api.nvidia.com/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.api.nvidia.com/nim',
    defaultModels: ['meta/llama-3.3-70b-instruct'],
  },
  xai: {
    type: 'xai', label: 'xAI (Grok)', baseUrl: 'https://api.x.ai/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.x.ai',
    defaultModels: ['grok-3-mini', 'grok-3'],
  },
  voyage: {
    // Embeddings provider: usable for /models discovery and future
    // embedding routes; it does not serve chat completions.
    type: 'voyage', label: 'Voyage AI (embeddings)', baseUrl: 'https://api.voyageai.com/v1',
    apiStyle: 'openai', local: false, keyRequired: true,
    docsUrl: 'https://docs.voyageai.com',
    defaultModels: ['voyage-3', 'voyage-3-lite'],
  },
  ollama: {
    type: 'ollama', label: 'Ollama (local)', baseUrl: 'http://localhost:11434/v1',
    apiStyle: 'openai', local: true, keyRequired: false,
    docsUrl: 'https://ollama.com',
    defaultModels: [],
  },
  'lm-studio': {
    type: 'lm-studio', label: 'LM Studio (local)', baseUrl: 'http://localhost:1234/v1',
    apiStyle: 'openai', local: true, keyRequired: false,
    docsUrl: 'https://lmstudio.ai/docs',
    defaultModels: [],
  },
  magnitude: {
    type: 'magnitude', label: 'Magnitude (local)', baseUrl: 'http://127.0.0.1:10100/inference/v1',
    apiStyle: 'openai', local: true, keyRequired: false,
    docsUrl: 'https://magnitude.dev',
    defaultModels: [],
  },
  'localbotz-engine': {
    type: 'localbotz-engine', label: 'LocalBotz Engine (local)', baseUrl: 'http://127.0.0.1:18721/engine/v1',
    apiStyle: 'openai', local: true, keyRequired: false,
    docsUrl: '',
    defaultModels: [],
  },
  'custom-openai': {
    type: 'custom-openai', label: 'Custom (OpenAI-compatible)', baseUrl: '',
    apiStyle: 'openai', local: false, keyRequired: false,
    docsUrl: '',
    defaultModels: [],
  },
  'custom-anthropic': {
    type: 'custom-anthropic', label: 'Custom (Anthropic Messages)', baseUrl: '',
    apiStyle: 'anthropic', local: false, keyRequired: false,
    docsUrl: '',
    defaultModels: [],
  },
};

// Legacy type from hub v0.1-v0.4: behaves as custom-openai.
const LEGACY_TYPE_ALIASES = { custom: 'custom-openai' };

const LOCAL_PROVIDER_TYPES = Object.values(PROVIDER_PRESETS)
  .filter((p) => p.local).map((p) => p.type);

function providerPreset(type) {
  const key = LEGACY_TYPE_ALIASES[type] || type;
  return PROVIDER_PRESETS[key] || null;
}

function isLocalProviderType(type) {
  const preset = providerPreset(type);
  return Boolean(preset && preset.local);
}

function isAnthropicStyleType(type) {
  const preset = providerPreset(type);
  return Boolean(preset && preset.apiStyle === 'anthropic');
}

function providerPresetsList() {
  return Object.values(PROVIDER_PRESETS).map((p) => ({ ...p, defaultModels: [...p.defaultModels] }));
}

/** Model ids from a provider /models response (OpenAI + Anthropic
 * shapes, plus Ollama-style { models: [{ name }] }). */
function parseModelsResponse(json) {
  if (!json || typeof json !== 'object') return [];
  const list = Array.isArray(json.data) ? json.data
    : Array.isArray(json.models) ? json.models : [];
  const ids = [];
  for (const item of list) {
    const id = typeof item === 'string' ? item
      : item && (item.id || item.name);
    if (id && !ids.includes(String(id))) ids.push(String(id));
  }
  return ids;
}

// ---------- routing groups ----------
const ROUTING_STRATEGIES = ['smart', 'round-robin', 'cheapest', 'fastest'];

function cleanMembers(input) {
  if (!Array.isArray(input)) throw new Error('members must be an array of { providerId, model }.');
  return input
    .filter((m) => m && m.providerId && m.model)
    .map((m) => ({ providerId: String(m.providerId), model: String(m.model) }));
}

/** Validate a routing-group create/update payload. `base` supplies
 * current values for partial updates. Throws Error on bad input. */
function validateRoutingGroup(input, base = {}) {
  const src = input && typeof input === 'object' ? input : {};
  const name = src.name !== undefined ? String(src.name).trim() : String(base.name || '');
  if (!name) throw new Error('Routing group needs a name.');
  const strategy = src.strategy !== undefined ? String(src.strategy) : (base.strategy || 'smart');
  if (!ROUTING_STRATEGIES.includes(strategy)) {
    throw new Error(`strategy must be one of: ${ROUTING_STRATEGIES.join(', ')}.`);
  }
  const members = src.members !== undefined ? cleanMembers(src.members) : cleanMembers(base.members || []);
  return { name, strategy, members };
}

function providerMap(providers) {
  const map = new Map();
  for (const p of providers || []) map.set(p.id, p);
  return map;
}

/** Recent usage stats for one member (provider+model). Matches by
 * providerId when the row has one, else by provider name (old rows). */
function memberStats(member, provider, usage, recentLimit = 20) {
  const rows = [];
  for (let i = (usage || []).length - 1; i >= 0 && rows.length < recentLimit; i -= 1) {
    const u = usage[i];
    if (!u || u.model !== member.model) continue;
    const sameProvider = u.providerId
      ? u.providerId === member.providerId
      : provider && u.provider === provider.name;
    if (sameProvider) rows.push(u);
  }
  if (!rows.length) return { samples: 0, errorRate: 0, avgLatencyMs: null };
  const errors = rows.filter((u) => u.status >= 400).length;
  const latencies = rows
    .map((u) => Number(u.durationMs) || Number(u.latencyMs) || 0)
    .filter((n) => n > 0);
  return {
    samples: rows.length,
    errorRate: errors / rows.length,
    avgLatencyMs: latencies.length
      ? latencies.reduce((s, n) => s + n, 0) / latencies.length : null,
  };
}

/**
 * Order a group's members for one request (failover walks this list).
 * ctx: { providers, usage, now (ms), cursor }
 * Returns { routes: [{providerId, model}], nextCursor } — the caller
 * persists nextCursor on the group (round-robin only; other
 * strategies return the cursor unchanged).
 */
function orderGroupMembers(group, ctx = {}) {
  const members = cleanMembers(group && group.members ? group.members : []);
  const cursor = Number(ctx.cursor ?? (group && group.cursor) ?? 0) || 0;
  if (!members.length) return { routes: [], nextCursor: cursor };
  const providers = providerMap(ctx.providers);
  const usage = ctx.usage || [];
  const now = ctx.now || Date.now();
  const strategy = ROUTING_STRATEGIES.includes(group.strategy) ? group.strategy : 'smart';

  if (strategy === 'round-robin') {
    const start = ((cursor % members.length) + members.length) % members.length;
    return {
      routes: members.slice(start).concat(members.slice(0, start)),
      nextCursor: cursor + 1,
    };
  }

  const decorated = members.map((member, index) => {
    const provider = providers.get(member.providerId) || null;
    const stats = memberStats(member, provider, usage);
    const cooldownUntil = provider && provider.health && provider.health.cooldownUntil
      ? new Date(provider.health.cooldownUntil).getTime() : 0;
    const healthy = Boolean(provider && provider.enabled !== false
      && cooldownUntil <= now
      && !(provider.health && provider.health.status === 'error'));
    const priceIn = provider ? Number(provider.priceInputPer1M || 0) : 0;
    const priceOut = provider ? Number(provider.priceOutputPer1M || 0) : 0;
    const priceKnown = Boolean(provider)
      && (isLocalProviderType(provider.type) || priceIn > 0 || priceOut > 0);
    return {
      member, index, provider, stats, healthy,
      price: priceKnown ? priceIn + priceOut : Infinity,
      latency: stats.avgLatencyMs === null ? Infinity : stats.avgLatencyMs,
    };
  });

  const byIndex = (a, b) => a.index - b.index;
  if (strategy === 'cheapest') {
    decorated.sort((a, b) => (a.price - b.price) || byIndex(a, b));
  } else if (strategy === 'fastest') {
    decorated.sort((a, b) => (a.latency - b.latency) || byIndex(a, b));
  } else { // smart: healthy + not cooling down first, then lowest
    // recent error rate, then lowest recent latency; unknown last.
    decorated.sort((a, b) => (Number(b.healthy) - Number(a.healthy))
      || (a.stats.errorRate - b.stats.errorRate)
      || (a.latency - b.latency)
      || byIndex(a, b));
  }
  return { routes: decorated.map((d) => d.member), nextCursor: cursor };
}

function findGroup(state, groupId) {
  return (state.routingGroups || []).find((g) => g.id === groupId) || null;
}

/**
 * Resolve a requested model to ordered routes.
 *  - "group:<id>"          -> that routing group
 *  - alias with aliasGroups[alias] set -> that group (takes
 *    precedence over the alias's own routes)
 *  - otherwise             -> the alias's configured routes
 * With advanceRoundRobin the returned nextCursor must be persisted
 * by the caller; peek calls (access checks) must not advance it.
 */
function resolveRoutes(state, model, { advanceRoundRobin = false, now = Date.now() } = {}) {
  const requested = String(model || '');
  let group = null;
  let via = 'alias';
  if (requested.startsWith('group:')) {
    group = findGroup(state, requested.slice('group:'.length));
    via = 'group';
    if (!group) return { requested, via, group: null, routes: [], nextCursor: null };
  } else if (state.aliasGroups && state.aliasGroups[requested]) {
    group = findGroup(state, state.aliasGroups[requested]);
    via = 'alias-group';
    if (!group) return { requested, via, group: null, routes: [], nextCursor: null };
  }
  if (group) {
    const { routes, nextCursor } = orderGroupMembers(group, {
      providers: state.providers, usage: state.usage, now,
    });
    return {
      requested, via, group, routes,
      nextCursor: advanceRoundRobin && group.strategy === 'round-robin' ? nextCursor : null,
    };
  }
  const routes = (state.aliases && state.aliases[requested]) || [];
  if (routes.length) {
    return { requested, via: 'alias', group: null, routes: cleanMembers(routes), nextCursor: null };
  }
  // Direct route "<providerId>:<model>" — used by Service model
  // per-task overrides to pin one configured provider/model. The
  // provider id must exist; the model part may itself contain
  // colons (e.g. Ollama "qwen2.5:7b").
  const sep = requested.indexOf(':');
  if (sep > 0) {
    const providerId = requested.slice(0, sep);
    const model = requested.slice(sep + 1);
    if (model && (state.providers || []).some((p) => p.id === providerId)) {
      return {
        requested, via: 'direct', group: null,
        routes: [{ providerId, model }], nextCursor: null,
      };
    }
  }
  return { requested, via: 'alias', group: null, routes: [], nextCursor: null };
}

/**
 * Hub-key model access (allowedAliases). Simple, documented rule:
 * empty allowedAliases = everything allowed. Otherwise the request
 * is allowed if the list contains the requested model string
 * ("hub-cheap" or "group:<id>"), or — for group-resolved requests —
 * the group id or group name. An alias assigned to a group is
 * therefore allowed by listing the alias (usual case) or the group.
 */
function modelAllowedForKey(hubKey, resolved) {
  const allowed = hubKey && Array.isArray(hubKey.allowedAliases) ? hubKey.allowedAliases : [];
  if (!allowed.length) return true;
  if (allowed.includes(resolved.requested)) return true;
  if (resolved.group
    && (allowed.includes(resolved.group.id)
      || allowed.includes(resolved.group.name)
      || allowed.includes(`group:${resolved.group.id}`))) return true;
  return false;
}

// ---------- profiles ----------
function seedProfiles() {
  // Built-in starting points. Mappings start empty (= "leave current
  // routing unchanged" on apply) until the admin assigns groups /
  // routes to them; applying an untouched seed never wipes routes.
  return [
    {
      id: 'profile-budget', name: 'Budget', builtin: true,
      description: 'Route every alias to the cheapest suitable models.',
      aliasGroups: {}, aliases: {},
    },
    {
      id: 'profile-focus', name: 'Focus', builtin: true,
      description: 'Balanced quality and speed for everyday coding and office work.',
      aliasGroups: {}, aliases: {},
    },
    {
      id: 'profile-quality', name: 'Quality', builtin: true,
      description: 'Best available models first, cost second.',
      aliasGroups: {}, aliases: {},
    },
  ];
}

function cleanAliases(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new Error('aliases must be an object like { "hub-cheap": [{ providerId, model }] }.');
  }
  const clean = {};
  for (const [alias, routes] of Object.entries(input)) {
    if (!/^[a-zA-Z0-9._-]+$/.test(alias) || !Array.isArray(routes)) continue;
    clean[alias] = cleanMembers(routes);
  }
  return clean;
}

function cleanAliasGroups(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) {
    throw new Error('aliasGroups must be an object like { "hub-cheap": "<groupId>" }.');
  }
  const clean = {};
  for (const [alias, groupId] of Object.entries(input)) {
    if (!/^[a-zA-Z0-9._-]+$/.test(alias)) continue;
    // null / "" clears the assignment for that alias.
    clean[alias] = groupId ? String(groupId) : null;
  }
  return clean;
}

/** Validate a profile create/update payload (partial with base). */
function validateProfile(input, base = {}) {
  const src = input && typeof input === 'object' ? input : {};
  const name = src.name !== undefined ? String(src.name).trim() : String(base.name || '');
  if (!name) throw new Error('Profile needs a name.');
  return {
    name,
    description: src.description !== undefined
      ? String(src.description).slice(0, 500) : String(base.description || ''),
    aliasGroups: src.aliasGroups !== undefined
      ? cleanAliasGroups(src.aliasGroups) : cleanAliasGroups(base.aliasGroups || {}),
    aliases: src.aliases !== undefined
      ? cleanAliases(src.aliases) : cleanAliases(base.aliases || {}),
  };
}

/**
 * Compute the state after applying a profile (pure; server assigns
 * + saves once, so the switch is atomic for every agent).
 * Merge semantics: each alias in profile.aliases replaces that
 * alias's routes; each profile.aliasGroups entry sets (or, when
 * null, clears) that alias's group. Aliases the profile does not
 * mention keep their current routing — an empty seed profile is a
 * no-op besides becoming the active profile.
 */
function applyProfileToState(state, profile) {
  const aliases = {};
  for (const [alias, routes] of Object.entries(state.aliases || {})) {
    aliases[alias] = cleanMembers(routes);
  }
  for (const [alias, routes] of Object.entries(profile.aliases || {})) {
    aliases[alias] = cleanMembers(routes);
  }
  const aliasGroups = { ...(state.aliasGroups || {}) };
  for (const [alias, groupId] of Object.entries(profile.aliasGroups || {})) {
    if (groupId) aliasGroups[alias] = String(groupId);
    else delete aliasGroups[alias];
  }
  return { aliases, aliasGroups, activeProfileId: profile.id };
}

// ---------- quota aggregation ----------
function round6(n) { return Math.round(n * 1e6) / 1e6; }

/**
 * byModel / byAgent / byDay aggregates from usage rows.
 * Rows with no model (all-routes-failed) count toward byAgent/byDay
 * but not byModel. byDay is zero-filled for the last 30 UTC days.
 */
function buildQuotaAggregates(usage, { now = new Date() } = {}) {
  const rows = Array.isArray(usage) ? usage : [];
  const byModelMap = new Map();
  const byAgentMap = new Map();
  const byDayMap = new Map();
  const bump = (map, key, seed, row) => {
    const entry = map.get(key) || seed;
    entry.requests += 1;
    entry.tokens += (row.usage && Number(row.usage.total_tokens)) || 0;
    entry.costUsd += Number(row.estimatedCostUsd || 0);
    map.set(key, entry);
  };
  for (const row of rows) {
    if (!row) continue;
    if (row.model) {
      bump(byModelMap, `${row.provider || ''}\0${row.model}`,
        { model: row.model, provider: row.provider || null, requests: 0, tokens: 0, costUsd: 0 }, row);
    }
    bump(byAgentMap, row.hubKeyName || 'unknown',
      { hubKeyName: row.hubKeyName || 'unknown', requests: 0, tokens: 0, costUsd: 0 }, row);
    const day = String(row.timestamp || '').slice(0, 10);
    if (day) {
      bump(byDayMap, day, { day, requests: 0, tokens: 0, costUsd: 0 }, row);
    }
  }
  const finish = (list) => list
    .map((e) => ({ ...e, costUsd: round6(e.costUsd) }))
    .sort((a, b) => b.requests - a.requests);
  const byDay = [];
  for (let i = 29; i >= 0; i -= 1) {
    const day = new Date(now.getTime() - i * 86400000).toISOString().slice(0, 10);
    const entry = byDayMap.get(day) || { day, requests: 0, tokens: 0, costUsd: 0 };
    byDay.push({ ...entry, costUsd: round6(entry.costUsd) });
  }
  return {
    byModel: finish([...byModelMap.values()]),
    byAgent: finish([...byAgentMap.values()]),
    byDay,
  };
}

module.exports = {
  PROVIDER_PRESETS, LEGACY_TYPE_ALIASES, LOCAL_PROVIDER_TYPES,
  providerPreset, isLocalProviderType, isAnthropicStyleType,
  providerPresetsList, parseModelsResponse,
  ROUTING_STRATEGIES, cleanMembers, validateRoutingGroup,
  memberStats, orderGroupMembers, findGroup, resolveRoutes,
  modelAllowedForKey,
  seedProfiles, cleanAliases, cleanAliasGroups, validateProfile,
  applyProfileToState,
  buildQuotaAggregates,
};
