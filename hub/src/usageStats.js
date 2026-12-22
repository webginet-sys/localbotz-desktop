'use strict';
/*
 * Usage analytics aggregation (phase 1.2) — pure functions over the
 * hub usage log so they can be unit-tested with seeded rows.
 *
 * A usage row: { timestamp (ISO), alias, provider, model, status,
 *   latencyMs, ttftMs?, durationMs?, streamed, failover,
 *   usage: { prompt_tokens, completion_tokens, total_tokens,
 *            cached_tokens? } | null, usageEstimated?, estimatedCostUsd }
 * Older rows may lack ttftMs/durationMs/cached_tokens — aggregation
 * treats missing values as "not measured", never as zero.
 */

const DAY_MS = 86400000;

function num(v) {
  const n = Number(v);
  return Number.isFinite(n) && n > 0 ? n : 0;
}

/** Cached-input tokens from the shapes providers actually return. */
function cachedTokensOf(usage) {
  if (!usage) return 0;
  return num(usage.cached_tokens)
    || num(usage.cache_read_input_tokens) // Anthropic
    || num(usage.cached_input_tokens)
    || num(usage.prompt_tokens_details && usage.prompt_tokens_details.cached_tokens) // OpenAI
    || num(usage.input_tokens_details && usage.input_tokens_details.cached_tokens);
}

/** Normalize any provider usage object to one shape (or null). */
function normalizeUsage(usage) {
  if (!usage || typeof usage !== 'object') return null;
  const input = num(usage.prompt_tokens ?? usage.input_tokens);
  const output = num(usage.completion_tokens ?? usage.output_tokens);
  const total = num(usage.total_tokens) || input + output;
  if (!total && !input && !output) return null;
  return {
    prompt_tokens: input,
    completion_tokens: output,
    total_tokens: total,
    cached_tokens: Math.min(cachedTokensOf(usage), input || cachedTokensOf(usage)),
  };
}

/** Rough token estimate (~4 chars/token) when a provider reports no
 * usage. Always labeled estimated by the caller. */
function estimateTokens(text) {
  const s = typeof text === 'string' ? text : '';
  return s ? Math.max(1, Math.ceil(s.length / 4)) : 0;
}

function estimateUsage(promptText, completionText) {
  const input = estimateTokens(promptText);
  const output = estimateTokens(completionText);
  if (!input && !output) return null;
  return { prompt_tokens: input, completion_tokens: output, total_tokens: input + output, cached_tokens: 0 };
}

function dayKey(date) {
  return date.toISOString().slice(0, 10); // UTC day, matches existing usage code
}

/** Generation speed tok/s for one row, or null when not measurable.
 * Streaming: output tokens over (duration - TTFT). Non-streaming:
 * output tokens over full duration. */
function generationSpeed(row) {
  const output = row.usage ? num(row.usage.completion_tokens) : 0;
  const duration = num(row.durationMs) || num(row.latencyMs);
  if (!output || !duration) return null;
  const genMs = row.streamed && num(row.ttftMs) && row.ttftMs < duration
    ? duration - row.ttftMs
    : duration;
  if (genMs <= 0) return null;
  return output / (genMs / 1000);
}

function modelKey(row) {
  return row.model || row.alias || 'unknown';
}

/**
 * Aggregate usage rows for the Usage screen.
 * opts: { range: 'today'|'all', model: string|null, now: Date }
 * Heatmap/streak always cover the past 365 days (model-filtered),
 * independent of the today/all toggle — like the reference screen.
 */
function aggregateUsage(rows, opts = {}) {
  const now = opts.now instanceof Date ? opts.now : new Date();
  const range = opts.range === 'today' ? 'today' : 'all';
  const model = opts.model || null;
  const today = dayKey(now);
  const all = Array.isArray(rows) ? rows : [];

  const models = [...new Set(all.map(modelKey))].sort();
  const filtered = model ? all.filter((r) => modelKey(r) === model) : all;
  const scoped = range === 'today'
    ? filtered.filter((r) => String(r.timestamp || '').startsWith(today))
    : filtered;

  const totals = {
    requests: scoped.length,
    errors: scoped.filter((r) => r.status >= 400).length,
    failovers: scoped.filter((r) => r.failover).length,
    inputTokens: 0, outputTokens: 0, cachedTokens: 0, totalTokens: 0,
    estimatedRows: 0,
    estimatedCostUsd: 0,
    avgGenerationSpeedTokPerSec: null,
    avgTtftMs: null,
    avgLatencyMs: null,
  };
  let speedSum = 0; let speedCount = 0;
  let ttftSum = 0; let ttftCount = 0;
  let latencySum = 0; let latencyCount = 0;
  for (const r of scoped) {
    const u = normalizeUsage(r.usage);
    if (u) {
      totals.inputTokens += u.prompt_tokens;
      totals.outputTokens += u.completion_tokens;
      totals.cachedTokens += u.cached_tokens;
      totals.totalTokens += u.total_tokens;
      if (r.usageEstimated) totals.estimatedRows += 1;
    }
    totals.estimatedCostUsd += Number(r.estimatedCostUsd || 0);
    const speed = generationSpeed(r);
    if (speed) { speedSum += speed; speedCount += 1; }
    if (num(r.ttftMs)) { ttftSum += r.ttftMs; ttftCount += 1; }
    const lat = num(r.durationMs) || num(r.latencyMs);
    if (lat) { latencySum += lat; latencyCount += 1; }
  }
  totals.estimatedCostUsd = Math.round(totals.estimatedCostUsd * 1e6) / 1e6;
  if (speedCount) totals.avgGenerationSpeedTokPerSec = Math.round((speedSum / speedCount) * 10) / 10;
  if (ttftCount) totals.avgTtftMs = Math.round(ttftSum / ttftCount);
  if (latencyCount) totals.avgLatencyMs = Math.round(latencySum / latencyCount);

  // Past-365-days daily series (zero-filled) for the heatmap.
  const byDay = new Map();
  for (const r of filtered) {
    const d = String(r.timestamp || '').slice(0, 10);
    if (!d) continue;
    const entry = byDay.get(d) || { date: d, tokens: 0, requests: 0 };
    const u = normalizeUsage(r.usage);
    entry.tokens += u ? u.total_tokens : 0;
    entry.requests += 1;
    byDay.set(d, entry);
  }
  const daily = [];
  for (let i = 364; i >= 0; i -= 1) {
    const d = dayKey(new Date(now.getTime() - i * DAY_MS));
    daily.push(byDay.get(d) || { date: d, tokens: 0, requests: 0 });
  }
  const tokensPastYear = daily.reduce((s, d) => s + d.tokens, 0);

  // Current streak: consecutive active days ending today (or yesterday,
  // so the streak doesn't read 0 before today's first request).
  let streakDays = 0;
  let cursor = byDay.has(today) && byDay.get(today).requests > 0 ? 0 : 1;
  for (;;) {
    const d = dayKey(new Date(now.getTime() - cursor * DAY_MS));
    const entry = byDay.get(d);
    if (!entry || entry.requests === 0) break;
    streakDays += 1;
    cursor += 1;
    if (cursor > 3660) break;
  }

  return { range, model, models, totals, daily, tokensPastYear, streakDays };
}

module.exports = {
  cachedTokensOf, normalizeUsage, estimateTokens, estimateUsage,
  generationSpeed, aggregateUsage,
};
