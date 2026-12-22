'use strict';
/*
 * Privacy masking (phase 2A) — original Webginet Team implementation.
 *
 * Detects secrets / personal data in prompt text, replaces each value
 * with a stable per-request placeholder ({{EMAIL_1}}), and restores the
 * original values in the provider's reply (including streamed chunks
 * where a placeholder may be split across chunk boundaries, and
 * tool-call argument JSON strings).
 *
 * Modes per kind: "mask" (replace), "warn" (send as-is, log),
 * "block" (refuse the request). The masking log only ever records
 * kind + length + first <=3 chars — never the full value.
 *
 * Pure module: no I/O, no store access. server.js wires it into
 * executeChat and persists settings/log.
 */

const MASK_KINDS = ['api_key', 'email', 'card', 'iban', 'private_key', 'custom'];
const MASK_MODES = ['mask', 'warn', 'block'];

const DEFAULT_MASKING = {
  // Opt-in: existing installs keep current behaviour until the admin
  // turns masking on in Settings. Modes default to mask for every kind.
  enabled: false,
  modes: {
    api_key: 'mask', email: 'mask', card: 'mask',
    iban: 'mask', private_key: 'mask', custom: 'mask',
  },
  customWords: [], // literal words/phrases (case-insensitive) -> kind "custom"
  customPatterns: [], // [{ name, pattern }] regex sources -> kind "custom"
  neverMask: [], // exact values that are always exempt
};

function isPlainObject(v) {
  return Boolean(v) && typeof v === 'object' && !Array.isArray(v);
}

function cleanStringList(input, field, cap) {
  if (input === undefined) return undefined;
  if (!Array.isArray(input)) throw new Error(`masking.${field} must be an array of strings.`);
  const out = [];
  for (const item of input) {
    const s = String(item == null ? '' : item).trim();
    if (s && !out.includes(s)) out.push(s);
    if (out.length > cap) throw new Error(`masking.${field} is limited to ${cap} entries.`);
  }
  return out;
}

/**
 * Validate + normalize masking settings. `input` may be partial when
 * `base` is given (admin PUT merges); without base, defaults fill gaps.
 * Throws Error with a plain message on invalid input — callers that
 * must fail closed (executeChat) treat a throw as "refuse request".
 */
function normalizeMaskingSettings(input, base) {
  const src = isPlainObject(input) ? input : {};
  const fallback = isPlainObject(base) ? base : DEFAULT_MASKING;
  const out = {
    enabled: src.enabled !== undefined ? Boolean(src.enabled) : Boolean(fallback.enabled),
    modes: { ...DEFAULT_MASKING.modes, ...(isPlainObject(fallback.modes) ? fallback.modes : {}) },
    customWords: [...(fallback.customWords || [])],
    customPatterns: (fallback.customPatterns || []).map((p) => ({ name: String(p.name || ''), pattern: String(p.pattern || '') })),
    neverMask: [...(fallback.neverMask || [])],
  };
  if (src.modes !== undefined) {
    if (!isPlainObject(src.modes)) throw new Error('masking.modes must be an object like { "email": "mask" }.');
    for (const [kind, mode] of Object.entries(src.modes)) {
      if (!MASK_KINDS.includes(kind)) throw new Error(`Unknown masking kind "${kind}". Kinds: ${MASK_KINDS.join(', ')}.`);
      if (!MASK_MODES.includes(mode)) throw new Error(`masking.modes.${kind} must be one of: ${MASK_MODES.join(', ')}.`);
      out.modes[kind] = mode;
    }
  }
  const words = cleanStringList(src.customWords, 'customWords', 200);
  if (words !== undefined) out.customWords = words;
  const never = cleanStringList(src.neverMask, 'neverMask', 200);
  if (never !== undefined) out.neverMask = never;
  if (src.customPatterns !== undefined) {
    if (!Array.isArray(src.customPatterns)) throw new Error('masking.customPatterns must be an array of { name, pattern }.');
    if (src.customPatterns.length > 50) throw new Error('masking.customPatterns is limited to 50 patterns.');
    out.customPatterns = src.customPatterns.map((p, i) => {
      if (!isPlainObject(p) || !String(p.pattern || '')) {
        throw new Error(`masking.customPatterns[${i}] needs a non-empty "pattern" (regex source).`);
      }
      const pattern = String(p.pattern);
      if (pattern.length > 500) throw new Error(`masking.customPatterns[${i}].pattern is too long (max 500 chars).`);
      try { new RegExp(pattern, 'g'); } catch (e) {
        throw new Error(`masking.customPatterns[${i}] is not a valid regex: ${e.message}`);
      }
      return { name: String(p.name || `pattern-${i + 1}`).slice(0, 80), pattern };
    });
  }
  // Re-validate stored patterns too, so corrupt settings fail closed
  // in executeChat instead of silently skipping a custom rule.
  for (const p of out.customPatterns) new RegExp(p.pattern, 'g');
  return out;
}

// ---------- checksum validators ----------
function luhnValid(digits) {
  let sum = 0;
  let double = false;
  for (let i = digits.length - 1; i >= 0; i -= 1) {
    let d = digits.charCodeAt(i) - 48;
    if (d < 0 || d > 9) return false;
    if (double) { d *= 2; if (d > 9) d -= 9; }
    sum += d;
    double = !double;
  }
  return digits.length >= 13 && sum % 10 === 0;
}

function ibanValid(raw) {
  const iban = String(raw || '').replace(/\s+/g, '').toUpperCase();
  if (!/^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$/.test(iban)) return false;
  if (iban.length < 15 || iban.length > 34) return false;
  const rearranged = iban.slice(4) + iban.slice(0, 4);
  let remainder = 0;
  for (const ch of rearranged) {
    const code = ch >= 'A' && ch <= 'Z' ? String(ch.charCodeAt(0) - 55) : ch;
    for (const digit of code) remainder = (remainder * 10 + (digit.charCodeAt(0) - 48)) % 97;
  }
  return remainder === 1;
}

// ---------- detectors ----------
// Each detector pushes { start, end, value, kind, priority } where
// [start,end) is the span to replace (for "Bearer <token>" and
// "api_key=<value>" only the secret part is replaced, the label stays).
function collectMatches(text, settings) {
  const matches = [];
  const push = (kind, priority, start, end, value) => {
    if (end > start && value) matches.push({ kind, priority, start, end, value });
  };
  const scan = (regex, kind, priority, validate) => {
    regex.lastIndex = 0;
    let m;
    while ((m = regex.exec(text)) !== null) {
      const value = m[1] !== undefined ? m[1] : m[0];
      const start = m.index + m[0].indexOf(value);
      if (!validate || validate(value, m)) push(kind, priority, start, start + value.length, value);
      if (m[0].length === 0) regex.lastIndex += 1;
    }
  };

  // Private keys first: a PEM block may contain strings other
  // detectors would otherwise claim piecemeal.
  scan(/-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[\s\S]*?-----END (?:[A-Z0-9]+ )*PRIVATE KEY-----/g,
    'private_key', 0);

  // Known API-key shapes (official provider / platform keys).
  scan(/\bsk-ant-[A-Za-z0-9_-]{10,}\b/g, 'api_key', 1);
  scan(/\bsk-(?:proj-)?[A-Za-z0-9_-]{16,}\b/g, 'api_key', 1);
  scan(/\bgithub_pat_[A-Za-z0-9_]{20,}\b/g, 'api_key', 1);
  scan(/\bgh[pousr]_[A-Za-z0-9]{20,}\b/g, 'api_key', 1);
  scan(/\bAKIA[0-9A-Z]{16}\b/g, 'api_key', 1);
  scan(/\bAIza[0-9A-Za-z_-]{20,}\b/g, 'api_key', 1);
  scan(/\bxox[bap]-[A-Za-z0-9-]{10,}\b/g, 'api_key', 1);

  // Bearer tokens: require token-like shape (digit/punctuation or long)
  // so prose like "Bearer authentication" is left alone.
  scan(/\bBearer\s+([A-Za-z0-9._~+/=-]{10,})/gi, 'api_key', 2,
    (v) => /\d/.test(v) || /[._~+/=-]/.test(v) || v.length >= 24);

  // Generic assignments: api_key=..., "password": "...", secret: ...
  const assignRe = /\b(?:api[_-]?key|apikey|access[_-]?token|auth[_-]?token|refresh[_-]?token|client[_-]?secret|private[_-]?key|secret|password|passwd)\b["']?\s*[:=]\s*(?:"([^"]{6,})"|'([^']{6,})'|([^\s"',;}\]]{6,}))/gi;
  assignRe.lastIndex = 0;
  let am;
  while ((am = assignRe.exec(text)) !== null) {
    let value = am[1] || am[2] || am[3];
    // Trim sentence punctuation glued to the end of the value.
    value = value.replace(/[.)\]]+$/, '');
    if (value.length < 6) continue;
    if (/^(your|example|placeholder|xxx+|\*+|<|\$\{|process\.env|os\.environ|null|undefined|true|false|none|changeme|redacted)/i.test(value)) continue;
    if (/^\{\{[A-Z_]+_\d+\}\}$/.test(value)) continue; // already a placeholder
    const start = am.index + am[0].indexOf(value);
    push('api_key', 2, start, start + value.length, value);
  }

  scan(/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g, 'email', 3);

  // IBAN before cards: an IBAN contains long digit runs.
  const ibanCandidate = (v) => ibanValid(v);
  scan(/\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,3})?\b/g, 'iban', 3, ibanCandidate);
  scan(/\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b/g, 'iban', 3, ibanCandidate);

  // Payment cards: 13-19 digits in card-like grouping (contiguous,
  // 4-4-4-4[-3], Amex 4-6-5, Diners 4-6-4), Luhn checksum +
  // plausible leading digit (2-6). Strict grouping avoids claiming
  // digit runs inside other identifiers (e.g. an invalid IBAN).
  const cardValid = (v) => {
    const digits = v.replace(/[ -]/g, '');
    return digits.length >= 13 && digits.length <= 19
      && digits[0] >= '2' && digits[0] <= '6' && luhnValid(digits);
  };
  scan(/\b\d{13,19}\b/g, 'card', 4, cardValid);
  scan(/\b\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}(?:[ -]\d{3})?\b/g, 'card', 4, cardValid);
  scan(/\b\d{4}[ -]\d{6}[ -]\d{5}\b/g, 'card', 4, cardValid);
  scan(/\b\d{4}[ -]\d{6}[ -]\d{4}\b/g, 'card', 4, cardValid);

  // Custom regex patterns, then literal custom words.
  for (const p of settings.customPatterns || []) {
    // Invalid stored pattern throws here -> caller fails closed.
    const re = new RegExp(p.pattern, 'g');
    let m;
    while ((m = re.exec(text)) !== null) {
      const value = m[1] !== undefined ? m[1] : m[0];
      if (value) {
        const start = m.index + m[0].indexOf(value);
        push('custom', 5, start, start + value.length, value);
      }
      if (m[0].length === 0) re.lastIndex += 1;
    }
  }
  for (const word of settings.customWords || []) {
    if (!word) continue;
    const escaped = word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`(?<![A-Za-z0-9])${escaped}(?![A-Za-z0-9])`, 'gi');
    let m;
    while ((m = re.exec(text)) !== null) {
      push('custom', 6, m.index, m.index + m[0].length, m[0]);
      if (m[0].length === 0) re.lastIndex += 1;
    }
  }

  // Resolve overlaps: earliest start, then detector priority, then
  // longest span wins. Never-mask exact values are exempt.
  const never = new Set(settings.neverMask || []);
  const sorted = matches
    .filter((m) => !never.has(m.value))
    .sort((a, b) => (a.start - b.start) || (a.priority - b.priority) || ((b.end - b.start) - (a.end - a.start)));
  const accepted = [];
  let coveredUntil = -1;
  for (const m of sorted) {
    if (m.start < coveredUntil) continue;
    accepted.push(m);
    coveredUntil = m.end;
  }
  return accepted;
}

/**
 * One masking session per request: placeholder numbering and the
 * value<->placeholder map are stable across every string masked in
 * the request (all messages, tool arguments in history, ...).
 */
class MaskSession {
  constructor(settings) {
    this.settings = normalizeMaskingSettings(settings);
    this.map = new Map(); // placeholder -> original value
    this.byValue = new Map(); // kind + '\0' + value -> placeholder
    this.counters = {};
    this.found = []; // public shape only: never carries full values
    this.foundKeys = new Set();
    this.blockedKinds = new Set();
  }

  placeholderFor(kind, value) {
    const key = `${kind}\0${value}`;
    let ph = this.byValue.get(key);
    if (!ph) {
      this.counters[kind] = (this.counters[kind] || 0) + 1;
      ph = `{{${kind.toUpperCase()}_${this.counters[kind]}}}`;
      this.byValue.set(key, ph);
      this.map.set(ph, value);
    }
    return ph;
  }

  noteFound(kind, value, action, placeholder) {
    const key = `${kind}\0${value}\0${action}`;
    if (this.foundKeys.has(key)) return;
    this.foundKeys.add(key);
    this.found.push({
      kind,
      placeholder: placeholder || null,
      length: value.length,
      firstChars: value.slice(0, 3),
      action, // 'mask' | 'warn' | 'block'
    });
  }

  maskText(text) {
    if (typeof text !== 'string' || !text) return text;
    const matches = collectMatches(text, this.settings);
    if (!matches.length) return text;
    let out = '';
    let cursor = 0;
    for (const m of matches) {
      const mode = this.settings.modes[m.kind] || 'mask';
      out += text.slice(cursor, m.start);
      if (mode === 'mask') {
        const ph = this.placeholderFor(m.kind, m.value);
        this.noteFound(m.kind, m.value, 'mask', ph);
        out += ph;
      } else {
        // warn: send as-is but log. block: caller refuses the request;
        // the value is left in place here only so the Try-it tester can
        // show what was found (executeChat never sends it).
        if (mode === 'block') this.blockedKinds.add(m.kind);
        this.noteFound(m.kind, m.value, mode, null);
        out += text.slice(m.start, m.end);
      }
      cursor = m.end;
    }
    out += text.slice(cursor);
    return out;
  }

  get blocked() { return [...this.blockedKinds]; }

  restoreText(text) { return restoreText(text, this.map); }
}

function createMasker(settings) { return new MaskSession(settings); }

/** One-shot convenience for the Try-it tester and tests. */
function maskText(text, settings) {
  const session = new MaskSession(settings);
  const masked = session.maskText(String(text == null ? '' : text));
  return {
    masked,
    found: session.found,
    blocked: session.blocked,
    map: session.map,
    restored: restoreText(masked, session.map),
  };
}

function restoreText(text, map) {
  if (typeof text !== 'string' || !text || !map || map.size === 0) return text;
  return text.replace(/\{\{[A-Z_]+_\d+\}\}/g, (ph) => (map.has(ph) ? map.get(ph) : ph));
}

// Keys whose string values are structural, not prompt content.
const SKIP_KEYS = new Set(['role', 'type', 'id', 'tool_call_id']);

/** Deep-walk a JSON value, masking every string (messages incl.
 * tool-call arguments in history). Returns a new value; the input
 * is not mutated. data: URLs (inline images) are left untouched. */
function maskDeep(value, session, keyHint) {
  if (typeof value === 'string') {
    if (SKIP_KEYS.has(keyHint) || value.startsWith('data:')) return value;
    return session.maskText(value);
  }
  if (Array.isArray(value)) return value.map((v) => maskDeep(v, session));
  if (isPlainObject(value)) {
    const out = {};
    for (const [k, v] of Object.entries(value)) out[k] = maskDeep(v, session, k);
    return out;
  }
  return value;
}

/** Restore placeholders deep in a response object. Tool-call
 * `arguments` JSON strings are parsed, restored, and re-stringified
 * so restored values containing quotes/newlines stay valid JSON. */
function restoreDeep(value, map, keyHint) {
  if (typeof value === 'string') {
    if (!map || map.size === 0 || !value.includes('{{')) return value;
    if (keyHint === 'arguments') {
      try {
        const parsed = JSON.parse(value);
        if (parsed && typeof parsed === 'object') {
          return JSON.stringify(restoreDeep(parsed, map));
        }
      } catch { /* not JSON: plain restore below */ }
    }
    return restoreText(value, map);
  }
  if (Array.isArray(value)) return value.map((v) => restoreDeep(v, map));
  if (isPlainObject(value)) {
    const out = {};
    for (const [k, v] of Object.entries(value)) out[k] = restoreDeep(v, map, k);
    return out;
  }
  return value;
}

function restoreToolArguments(args, map) {
  return restoreDeep(String(args == null ? '' : args), map, 'arguments');
}

/**
 * Streaming restorer: feed reply text chunks, get back text that is
 * safe to emit. A trailing partial placeholder (e.g. "{{EMA" with
 * "IL_1}}" still to come) is buffered until it completes or flush().
 */
class StreamRestorer {
  constructor(map) {
    this.map = map || new Map();
    this.buffer = '';
    this.placeholders = [...this.map.keys()];
  }

  push(chunk) {
    if (!chunk) return '';
    this.buffer += chunk;
    if (this.map.size === 0) {
      const out = this.buffer;
      this.buffer = '';
      return out;
    }
    // Hold back a suffix that could still grow into a placeholder:
    // a lone trailing "{", or "{{..." with no closing "}}" yet that
    // is a prefix of a known placeholder (or placeholder-shaped).
    let holdFrom = -1;
    const openIdx = this.buffer.lastIndexOf('{{');
    if (openIdx >= 0 && !this.buffer.slice(openIdx).includes('}}')) {
      const tail = this.buffer.slice(openIdx);
      if (this.placeholders.some((ph) => ph.startsWith(tail))
        || /^\{\{[A-Z_]*\d*$/.test(tail)) {
        holdFrom = openIdx;
      }
    } else if (this.buffer.endsWith('{')) {
      holdFrom = this.buffer.length - 1;
    }
    const ready = holdFrom >= 0 ? this.buffer.slice(0, holdFrom) : this.buffer;
    this.buffer = holdFrom >= 0 ? this.buffer.slice(holdFrom) : '';
    return restoreText(ready, this.map);
  }

  flush() {
    const out = restoreText(this.buffer, this.map);
    this.buffer = '';
    return out;
  }
}

function createStreamRestorer(map) { return new StreamRestorer(map); }

/**
 * OpenAI-style SSE restorer: feed raw upstream SSE text, get back SSE
 * text with placeholders restored in delta content / reasoning /
 * tool-call argument fragments (each fragment stream gets its own
 * buffering restorer, so placeholders split across chunks survive).
 * The [DONE] sentinel is held until flush() so flushed tails are
 * emitted before it.
 */
class SseRestorer {
  constructor(map) {
    this.map = map || new Map();
    this.buffer = '';
    this.restorers = new Map(); // stream key -> StreamRestorer
    this.sawDone = false;
    this.lastChunkShape = null;
  }

  restorerFor(key) {
    if (!this.restorers.has(key)) this.restorers.set(key, new StreamRestorer(this.map));
    return this.restorers.get(key);
  }

  rewriteEvent(rawEvent) {
    const lines = rawEvent.split('\n');
    const dataLines = lines.filter((l) => l.startsWith('data:'));
    if (!dataLines.length) return rawEvent ? `${rawEvent}\n\n` : '';
    const payload = dataLines.map((l) => l.slice(5).trim()).join('\n');
    if (payload === '[DONE]') { this.sawDone = true; return ''; }
    let ev;
    try { ev = JSON.parse(payload); } catch { return `${rawEvent}\n\n`; }
    if (ev && Array.isArray(ev.choices)) {
      this.lastChunkShape = { id: ev.id, model: ev.model };
      ev.choices.forEach((choice, ci) => {
        const delta = choice && choice.delta;
        if (!delta) return;
        for (const field of ['content', 'reasoning_content']) {
          if (typeof delta[field] === 'string' && delta[field]) {
            delta[field] = this.restorerFor(`${ci}:${field}`).push(delta[field]);
          }
        }
        if (Array.isArray(delta.tool_calls)) {
          delta.tool_calls.forEach((tc, ti) => {
            const fn = tc && tc.function;
            if (fn && typeof fn.arguments === 'string' && fn.arguments) {
              const idx = tc.index !== undefined ? tc.index : ti;
              fn.arguments = this.restorerFor(`${ci}:tool:${idx}`).push(fn.arguments);
            }
          });
        }
        if (delta.function_call && typeof delta.function_call.arguments === 'string'
          && delta.function_call.arguments) {
          delta.function_call.arguments = this.restorerFor(`${ci}:function_call`)
            .push(delta.function_call.arguments);
        }
      });
      return `data: ${JSON.stringify(ev)}\n\n`;
    }
    // Non-chunk JSON (usage-only chunk etc.): restore any strings.
    return `data: ${JSON.stringify(restoreDeep(ev, this.map))}\n\n`;
  }

  push(text) {
    this.buffer += String(text || '');
    let out = '';
    let idx;
    // Accept \n\n and \r\n\r\n event separators.
    while ((idx = this.buffer.search(/\r?\n\r?\n/)) >= 0) {
      const sepLen = this.buffer.slice(idx).match(/^\r?\n\r?\n/)[0].length;
      const rawEvent = this.buffer.slice(0, idx).replace(/\r/g, '');
      this.buffer = this.buffer.slice(idx + sepLen);
      out += this.rewriteEvent(rawEvent);
    }
    return out;
  }

  flush() {
    let out = '';
    if (this.buffer.trim()) out += this.rewriteEvent(this.buffer.replace(/\r/g, ''));
    this.buffer = '';
    // Emit any buffered placeholder tails as final delta chunk(s).
    for (const [key, restorer] of this.restorers) {
      const tail = restorer.flush();
      if (!tail) continue;
      const [ci, kind, toolIdx] = key.split(':');
      const delta = {};
      if (kind === 'tool') {
        delta.tool_calls = [{ index: Number(toolIdx) || 0, function: { arguments: tail } }];
      } else if (kind === 'function_call') {
        delta.function_call = { arguments: tail };
      } else {
        delta[kind] = tail;
      }
      out += `data: ${JSON.stringify({
        id: (this.lastChunkShape && this.lastChunkShape.id) || 'chatcmpl-hub',
        object: 'chat.completion.chunk',
        created: Math.floor(Date.now() / 1000),
        model: (this.lastChunkShape && this.lastChunkShape.model) || '',
        choices: [{ index: Number(ci) || 0, delta, finish_reason: null }],
      })}\n\n`;
    }
    if (this.sawDone) out += 'data: [DONE]\n\n';
    return out;
  }
}

function createSseRestorer(map) { return new SseRestorer(map); }

/** Log entries for the store: kind/length/firstChars only. */
function maskingLogEntries(found, { alias = null, hubKeyName = null, ts = new Date().toISOString() } = {}) {
  return (found || []).map((f) => ({
    ts,
    kind: f.kind,
    length: f.length,
    firstChars: String(f.firstChars || '').slice(0, 3),
    action: f.action,
    alias,
    hubKeyName,
  }));
}

module.exports = {
  MASK_KINDS, MASK_MODES, DEFAULT_MASKING,
  normalizeMaskingSettings,
  luhnValid, ibanValid, collectMatches,
  MaskSession, createMasker, maskText,
  restoreText, maskDeep, restoreDeep, restoreToolArguments,
  StreamRestorer, createStreamRestorer,
  SseRestorer, createSseRestorer,
  maskingLogEntries,
};
