#!/usr/bin/env node
'use strict';
/*
 * Creator Hub MCP server (stdio, JSON-RPC 2.0, zero dependencies).
 *
 * Lets MCP clients (Claude Code, other agents) call the local Creator Hub
 * through tools, using an employee/agent hub key — never a provider key.
 *
 * Env:
 *   CREATOR_HUB_URL  Hub base URL (default http://127.0.0.1:8787)
 *   CREATOR_HUB_KEY  Employee/agent hub key (ch_...) — required for most tools
 */
const HUB_URL = (process.env.CREATOR_HUB_URL || 'http://127.0.0.1:8787').replace(/\/$/, '');
const HUB_KEY = process.env.CREATOR_HUB_KEY || '';

const TOOLS = [
  {
    name: 'hub_chat',
    description: 'Send a chat request through Creator Hub using a model alias (hub-cheap, hub-fast, hub-quality). The hub routes to the configured official provider with automatic failover.',
    inputSchema: {
      type: 'object',
      properties: {
        alias: { type: 'string', description: 'Model alias, e.g. hub-fast', default: 'hub-fast' },
        messages: {
          type: 'array',
          description: 'OpenAI-style messages [{role, content}]',
          items: {
            type: 'object',
            properties: { role: { type: 'string' }, content: { type: 'string' } },
            required: ['role', 'content'],
          },
        },
        prompt: { type: 'string', description: 'Shortcut: a single user prompt (used if messages is omitted)' },
      },
    },
  },
  {
    name: 'hub_models',
    description: 'List the model aliases this hub key may use.',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'hub_usage',
    description: 'This hub key\'s usage this month: requests vs budget, tokens, estimated cost.',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'hub_health',
    description: 'Check that Creator Hub is up and list reachable aliases.',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'hub_submit_job',
    description: 'Submit a background chat job to the hub job queue (processed one at a time, retried once, survives hub restarts). Returns a job id.',
    inputSchema: {
      type: 'object',
      properties: {
        alias: { type: 'string', default: 'hub-fast' },
        messages: {
          type: 'array',
          items: {
            type: 'object',
            properties: { role: { type: 'string' }, content: { type: 'string' } },
            required: ['role', 'content'],
          },
        },
        prompt: { type: 'string', description: 'Shortcut: a single user prompt' },
        priority: { type: 'number', description: 'Higher runs first (-10..10), default 0' },
      },
    },
  },
  {
    name: 'hub_job_status',
    description: 'Get the status/result of a previously submitted job.',
    inputSchema: {
      type: 'object',
      properties: { jobId: { type: 'string', description: 'Job id returned by hub_submit_job' } },
      required: ['jobId'],
    },
  },
];

async function hubFetch(path, { method = 'GET', body, auth = true } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  if (auth) {
    if (!HUB_KEY) throw new Error('CREATOR_HUB_KEY env var is not set. Create a hub key in the Creator Hub dashboard (Employees & Agents) and pass it to this MCP server.');
    headers.Authorization = `Bearer ${HUB_KEY}`;
  }
  const r = await fetch(HUB_URL + path, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await r.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* raw */ }
  if (!r.ok) {
    const msg = (json && json.error && json.error.message) || text.slice(0, 300) || `HTTP ${r.status}`;
    throw new Error(`Creator Hub HTTP ${r.status}: ${msg}`);
  }
  return json;
}

function messagesFrom(args) {
  if (Array.isArray(args.messages) && args.messages.length) return args.messages;
  if (args.prompt) return [{ role: 'user', content: String(args.prompt) }];
  throw new Error('Provide either "messages" or "prompt".');
}

async function callTool(name, args = {}) {
  switch (name) {
    case 'hub_chat': {
      const data = await hubFetch('/v1/chat/completions', {
        method: 'POST',
        body: { model: args.alias || 'hub-fast', messages: messagesFrom(args) },
      });
      const content = data.choices && data.choices[0] && data.choices[0].message
        ? data.choices[0].message.content : '';
      return { text: content, data };
    }
    case 'hub_models': {
      const data = await hubFetch('/v1/models');
      return { text: (data.data || []).map((m) => m.id).join('\n'), data };
    }
    case 'hub_usage': {
      const data = await hubFetch('/v1/usage');
      return { text: JSON.stringify(data, null, 2), data };
    }
    case 'hub_health': {
      const health = await hubFetch('/healthz', { auth: false });
      let aliases = [];
      try {
        const models = await hubFetch('/v1/models');
        aliases = (models.data || []).map((m) => m.id);
      } catch (e) {
        return { text: `Hub is up (${JSON.stringify(health)}) but alias list failed: ${e.message}`, data: { health } };
      }
      return { text: `Creator Hub ok (v${health.version}). Aliases: ${aliases.join(', ') || 'none'}`, data: { health, aliases } };
    }
    case 'hub_submit_job': {
      const data = await hubFetch('/v1/jobs', {
        method: 'POST',
        body: { alias: args.alias || 'hub-fast', messages: messagesFrom(args), priority: args.priority || 0 },
      });
      return { text: `Job ${data.job.id} ${data.job.status}. Poll with hub_job_status.`, data };
    }
    case 'hub_job_status': {
      if (!args.jobId) throw new Error('jobId is required.');
      const data = await hubFetch(`/v1/jobs/${encodeURIComponent(args.jobId)}`);
      const job = data.job;
      const answer = job.status === 'done' && job.result && job.result.choices && job.result.choices[0]
        ? job.result.choices[0].message.content : '';
      return { text: answer || JSON.stringify(job, null, 2), data };
    }
    default:
      throw new Error(`Unknown tool: ${name}`);
  }
}

function send(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

async function handle(msg) {
  const { id, method, params } = msg;
  const isNotification = id === undefined || id === null;
  try {
    let result;
    if (method === 'initialize') {
      result = {
        protocolVersion: (params && params.protocolVersion) || '2024-11-05',
        capabilities: { tools: {} },
        serverInfo: { name: 'creator-hub', version: '0.4.0' },
      };
    } else if (method === 'notifications/initialized' || method === 'notifications/cancelled') {
      return; // notification: no response
    } else if (method === 'ping') {
      result = {};
    } else if (method === 'tools/list') {
      result = { tools: TOOLS };
    } else if (method === 'tools/call') {
      const name = params && params.name;
      const args = (params && params.arguments) || {};
      try {
        const { text, data } = await callTool(name, args);
        result = { content: [{ type: 'text', text: String(text) }], structuredContent: data, isError: false };
      } catch (e) {
        result = { content: [{ type: 'text', text: `Error: ${e.message}` }], isError: true };
      }
    } else {
      if (!isNotification) {
        send({ jsonrpc: '2.0', id, error: { code: -32601, message: `Method not found: ${method}` } });
      }
      return;
    }
    if (!isNotification) send({ jsonrpc: '2.0', id, result });
  } catch (e) {
    if (!isNotification) {
      send({ jsonrpc: '2.0', id, error: { code: -32603, message: e.message } });
    }
  }
}

// stdio transport: newline-delimited JSON (MCP standard). Also tolerate
// Content-Length framed input from clients that use it.
let buffer = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', (chunk) => {
  buffer += chunk;
  for (;;) {
    if (/^Content-Length:/i.test(buffer)) {
      const headerEnd = buffer.indexOf('\r\n\r\n');
      if (headerEnd < 0) return;
      const m = buffer.slice(0, headerEnd).match(/Content-Length:\s*(\d+)/i);
      if (!m) { buffer = ''; return; }
      const len = Number(m[1]);
      if (buffer.length < headerEnd + 4 + len) return;
      const body = buffer.slice(headerEnd + 4, headerEnd + 4 + len);
      buffer = buffer.slice(headerEnd + 4 + len);
      try { handle(JSON.parse(body)); } catch { /* ignore malformed */ }
      continue;
    }
    const nl = buffer.indexOf('\n');
    if (nl < 0) return;
    const line = buffer.slice(0, nl).trim();
    buffer = buffer.slice(nl + 1);
    if (!line) continue;
    try { handle(JSON.parse(line)); } catch { /* ignore malformed */ }
  }
});
