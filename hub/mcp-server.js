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
 *   LOCALBOTZ_SIDECAR_URL    LocalBotz sidecar base URL for the
 *                            youtube_* tools (default http://127.0.0.1:18721)
 *   LOCALBOTZ_SIDECAR_TOKEN  Per-launch sidecar bearer token. The
 *                            YouTube Data API key itself stays in the
 *                            LocalBotz secret store; it is never sent here.
 */
const HUB_URL = (process.env.CREATOR_HUB_URL || 'http://127.0.0.1:8787').replace(/\/$/, '');
const HUB_KEY = process.env.CREATOR_HUB_KEY || '';
const SIDECAR_URL = (process.env.LOCALBOTZ_SIDECAR_URL || 'http://127.0.0.1:18721').replace(/\/$/, '');
const SIDECAR_TOKEN = process.env.LOCALBOTZ_SIDECAR_TOKEN || '';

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
  {
    name: 'youtube_outliers',
    description: 'YouTube research via the LocalBotz sidecar (official YouTube Data API v3, key from the LocalBotz secret store): a channel\'s recent uploads ranked by outlier ratio vs its median views (>=3x = outlier).',
    inputSchema: {
      type: 'object',
      properties: {
        channel: { type: 'string', description: 'Channel @handle, channel id, URL or name' },
        limit: { type: 'number', description: 'Recent uploads to analyse (1-50, default 50)' },
      },
      required: ['channel'],
    },
  },
  {
    name: 'youtube_titles',
    description: 'Title patterns for a channel: word/bigram frequency in recent titles with average views per pattern.',
    inputSchema: {
      type: 'object',
      properties: {
        channel: { type: 'string', description: 'Channel @handle, channel id, URL or name' },
        limit: { type: 'number', description: 'Recent uploads to analyse (1-50, default 50)' },
      },
      required: ['channel'],
    },
  },
  {
    name: 'youtube_competitors',
    description: 'Compare 2-5 YouTube channels: subscribers, total views, uploads, median/mean recent views and outlier count.',
    inputSchema: {
      type: 'object',
      properties: {
        channels: {
          type: 'array',
          description: '2-5 channel @handles, ids, URLs or names',
          items: { type: 'string' },
        },
      },
      required: ['channels'],
    },
  },
  {
    name: 'youtube_trends',
    description: 'Trending videos (chart=mostPopular) for a region and optional category id.',
    inputSchema: {
      type: 'object',
      properties: {
        region: { type: 'string', description: 'ISO region code, e.g. US, PK, AE (default US)' },
        category_id: { type: 'string', description: 'Optional YouTube video category id, e.g. 27 = Education' },
        limit: { type: 'number', description: 'Videos to return (1-50, default 25)' },
      },
    },
  },
  {
    name: 'memory_search',
    description: 'Search LocalBotz Agent Memory (local SQLite store on the user PC): facts, preferences, decisions, people, projects, tasks, lessons. Ranked by semantic embeddings when configured, else full-text search; the result names the method used.',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'What to recall' },
        scope: { type: 'string', description: 'Optional scope filter: user, team, agent:<name>, project:<name>' },
        kind: { type: 'string', description: 'Optional kind filter: fact, preference, decision, person, project, task, lesson' },
        memory_type: { type: 'string', description: 'Optional type: episodic, semantic, procedural, working' },
        agent: { type: 'string', description: 'Agent context — restricts to user/team/that agent' },
        project: { type: 'string', description: 'Project context — restricts to user/team/that project' },
        as_of: { type: 'string', description: 'Optional ISO date: search facts as valid then' },
        limit: { type: 'number', description: 'Max results (default 10)' },
      },
      required: ['query'],
    },
  },
  {
    name: 'memory_add',
    description: 'Propose a new memory. It goes to the user Review queue in LocalBotz Memory and is only saved when the user approves it — never saved silently. Secrets (keys/passwords/tokens) are refused.',
    inputSchema: {
      type: 'object',
      properties: {
        title: { type: 'string' },
        content: { type: 'string' },
        scope: { type: 'string', description: 'user (default), team, agent:<name>, project:<name>' },
        kind: { type: 'string', description: 'fact (default), preference, decision, person, project, task, lesson' },
        tags: { type: 'array', items: { type: 'string' } },
        confidence: { type: 'number', description: '0-1 (default 0.7)' },
      },
      required: ['title', 'content'],
    },
  },
  {
    name: 'memory_list',
    description: 'List LocalBotz Agent Memories, newest/pinned first, with optional scope/kind filters.',
    inputSchema: {
      type: 'object',
      properties: {
        scope: { type: 'string' },
        kind: { type: 'string' },
        limit: { type: 'number', description: 'Max results (default 50)' },
      },
    },
  },
  {
    name: 'memory_forget',
    description: 'Permanently delete a memory by id. Approval-gated: without approved=true it only reports what would be deleted; ask the user first, then call again with approved=true.',
    inputSchema: {
      type: 'object',
      properties: {
        id: { type: 'string', description: 'Memory id from memory_search/memory_list' },
        approved: { type: 'boolean', description: 'True only after the user approved forgetting' },
      },
      required: ['id'],
    },
  },
  {
    name: 'memory_graph',
    description: 'Knowledge graph over LocalBotz Agent Memory: entities and relations extracted from memories. With entity set, returns its neighbors (depth hops) and their memories. agent/project enforce scope isolation.',
    inputSchema: {
      type: 'object',
      properties: {
        entity: { type: 'string', description: 'Optional entity name/id to traverse from' },
        depth: { type: 'number', description: 'Traversal depth 1-3 (default 1)' },
        scope: { type: 'string' },
        agent: { type: 'string', description: 'Agent context for scope isolation' },
        project: { type: 'string', description: 'Project context for scope isolation' },
        limit: { type: 'number' },
      },
    },
  },
  {
    name: 'memory_consolidate',
    description: 'Consolidate LocalBotz Agent Memory: dedupe, merge near-dupes, episodic summary proposals, decay/archive stale, conflict detection. Dry-run by default; applying needs approved=true after the user agrees.',
    inputSchema: {
      type: 'object',
      properties: {
        approved: { type: 'boolean', description: 'True only after the user approved applying the dry-run report' },
      },
    },
  },
  {
    name: 'memory_benchmark',
    description: 'Run the built-in Agent Memory recall benchmark (seeded sample set, real memories untouched): hit rate@k and latency.',
    inputSchema: {
      type: 'object',
      properties: { k: { type: 'number', description: 'Top-k cutoff (default 5)' } },
    },
  },
  {
    name: 'skills_list',
    description: 'List enabled LocalBotz skills and design tools installed from the skills registry (name, description, version, type).',
    inputSchema: {
      type: 'object',
      properties: {
        enabled_only: { type: 'boolean', description: 'Default true; false lists disabled skills too' },
      },
    },
  },
  {
    name: 'skills_get',
    description: 'Get one installed LocalBotz skill/design tool with its full SKILL.md/DESIGN.md instructions to follow.',
    inputSchema: {
      type: 'object',
      properties: {
        name: { type: 'string', description: 'Skill name from skills_list' },
      },
      required: ['name'],
    },
  },
  {
    name: 'youtube_transcript',
    description: 'Transcript of a video from its public caption track (no API key needed). Errors clearly when captions are disabled/none exist.',
    inputSchema: {
      type: 'object',
      properties: {
        video: { type: 'string', description: 'YouTube video URL or 11-character video id' },
        language: { type: 'string', description: 'Preferred caption language (default en)' },
      },
      required: ['video'],
    },
  },
  {
    name: 'feedback_list',
    description: 'List visual feedback sheets (annotated screenshots) with page/annotation counts and review status.',
    inputSchema: { type: 'object', properties: {} },
  },
  {
    name: 'feedback_get',
    description: 'Get one visual feedback sheet with pages, numbered annotations, coordinates, drag deltas and video timestamps.',
    inputSchema: {
      type: 'object',
      properties: { sheet_id: { type: 'string', description: 'Sheet id from feedback_list' } },
      required: ['sheet_id'],
    },
  },
  {
    name: 'employee_list',
    description: 'List AI Employees (@handle, role, department, model, open tasks). Employees run on hub provider APIs / local models.',
    inputSchema: { type: 'object', properties: {
      department: { type: 'string', description: 'Optional department filter' } } },
  },
  {
    name: 'task_create',
    description: 'Assign a task to an AI Employee by @handle in plain words. Returns a task code like V-0012 with the answer (or queued status with background=true).',
    inputSchema: { type: 'object', properties: {
      employee: { type: 'string', description: 'Employee @handle, e.g. maya' },
      prompt: { type: 'string', description: 'The task in plain words' },
      type: { type: 'string', description: 'video|image|writing|code|research|marketing|sales|design|ops|general (sets code prefix)' },
      background: { type: 'boolean', description: 'Queue and return immediately; use task_wait' } },
      required: ['employee', 'prompt'] },
  },
  {
    name: 'task_wait',
    description: 'Wait for / check an AI Employee task by code (e.g. V-0012) and return status + answer.',
    inputSchema: { type: 'object', properties: {
      code: { type: 'string', description: 'Task code' },
      timeout: { type: 'number', description: 'Seconds to wait (default 120)' } },
      required: ['code'] },
  },
  {
    name: 'task_reply',
    description: 'Send a follow-up reply on an AI Employee task; the employee answers in the same thread.',
    inputSchema: { type: 'object', properties: {
      code: { type: 'string', description: 'Task code' },
      message: { type: 'string', description: 'Follow-up message' } },
      required: ['code', 'message'] },
  },
  {
    name: 'employee_set_model',
    description: 'Change an AI Employee model/provider. Identity, memory, skills and task history are kept, with a summary carry-over.',
    inputSchema: { type: 'object', properties: {
      employee: { type: 'string', description: 'Employee @handle' },
      model: { type: 'string', description: 'New hub alias or model, e.g. hub-quality' } },
      required: ['employee', 'model'] },
  },
  {
    name: 'track_log',
    description: 'Log life tracking (water, nutrition, sleep, workout, spending, habits) from plain text like "drank 500ml water". Without confirmed=true it returns a proposal for the user to confirm — nothing is saved. After user confirms, call again with confirmed=true and the proposal.',
    inputSchema: { type: 'object', properties: {
      text: { type: 'string', description: 'What happened, in plain words' },
      confirmed: { type: 'boolean', description: 'True only after user confirmed the proposal' },
      proposal: { type: 'object', description: 'Proposal returned by the first call' } },
      required: ['text'] },
  },
  {
    name: 'track_query',
    description: 'Ask a question over local life-tracking data (spending by category, water this week, sleep average). Safe validated query — no raw SQL.',
    inputSchema: { type: 'object', properties: {
      question: { type: 'string', description: 'Natural-language question' } },
      required: ['question'] },
  },
  {
    name: 'builtin_tools_list',
    description: 'List the 19 LocalBotz built-in tools (Memory, Web browsing, Skill store, Documents, Credentials, Works, Image/Video generation, Agent management, Cards, Calculator, Message, Goal, Task tools, Canvas, Planner, Design Intelligence, Multi-Agent RAG, LocalBotz Agent) with actions, per-agent enabled/permission state and usage counts.',
    inputSchema: { type: 'object', properties: {
      agent: { type: 'string', description: 'Agent id/handle (default localbotz)' } } },
  },
  {
    name: 'builtin_tool_call',
    description: 'Call a LocalBotz built-in tool action, e.g. tool=calculator action=calculate args={expression:"2+3*4"}, tool=memory action=search, tool=cards action=render, tool=goal action=list. Per-agent permission applies: deny/disabled refuses, ask creates an approval for mutating actions, message.send and credentials.request_fill always need user approval in LocalBotz.',
    inputSchema: { type: 'object', properties: {
      agent: { type: 'string', description: 'Agent id/handle (default localbotz)' },
      tool: { type: 'string', description: 'Tool id from builtin_tools_list' },
      action: { type: 'string', description: 'Action name for that tool' },
      args: { type: 'object', description: 'Action arguments' } },
      required: ['tool', 'action'] },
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

// YouTube research lives in the LocalBotz sidecar (it holds the
// user's YouTube Data API key in the secret store). Forward there;
// surface a clear, actionable error when the sidecar or key is missing.
async function sidecarFetch(path, body, method = 'POST') {
  if (!SIDECAR_TOKEN) {
    throw new Error('LOCALBOTZ_SIDECAR_TOKEN env var is not set, so the youtube_*/memory_* tools cannot reach the LocalBotz sidecar. Start LocalBotz and pass its per-launch sidecar token (LOCALBOTZ_SIDECAR_URL defaults to http://127.0.0.1:18721).');
  }
  let r;
  try {
    r = await fetch(SIDECAR_URL + path, {
      method,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${SIDECAR_TOKEN}` },
      body: method === 'GET' ? undefined : JSON.stringify(body || {}),
    });
  } catch (e) {
    throw new Error(`LocalBotz sidecar not reachable at ${SIDECAR_URL} (${e.cause ? e.cause.code || e.message : e.message}). Start LocalBotz, or set LOCALBOTZ_SIDECAR_URL / LOCALBOTZ_SIDECAR_TOKEN for this MCP server.`);
  }
  const text = await r.text();
  let json = null;
  try { json = JSON.parse(text); } catch { /* raw */ }
  if (!r.ok) {
    const msg = (json && json.error) || text.slice(0, 300) || `HTTP ${r.status}`;
    // The sidecar's message already names the missing secret
    // (youtube-api-key) and where to add it; pass it through.
    throw new Error(`LocalBotz sidecar HTTP ${r.status}: ${msg}`);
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
    case 'youtube_outliers': {
      if (!args.channel) throw new Error('channel is required (@handle, channel id, URL or name).');
      const data = await sidecarFetch('/youtube/outliers', { channel: args.channel, limit: args.limit });
      const top = (data.videos || []).slice(0, 10)
        .map((v) => `${v.outlier_ratio}x  ${v.views} views  ${v.title}`).join('\n');
      return {
        text: `${data.channel ? data.channel.title : args.channel}: median ${data.median_views} views, ${data.outlier_count} outlier(s) >=${data.outlier_threshold_ratio}x\n${top}`,
        data,
      };
    }
    case 'youtube_titles': {
      if (!args.channel) throw new Error('channel is required (@handle, channel id, URL or name).');
      const data = await sidecarFetch('/youtube/titles', { channel: args.channel, limit: args.limit });
      const lines = (data.patterns || []).slice(0, 15)
        .map((p) => `"${p.pattern}" x${p.count}, avg ${p.avg_views} views`).join('\n');
      return { text: `Title patterns for ${data.channel ? data.channel.title : args.channel}:\n${lines}`, data };
    }
    case 'youtube_competitors': {
      if (!Array.isArray(args.channels) || args.channels.length < 2 || args.channels.length > 5) {
        throw new Error('channels must list 2-5 channels (@handles, ids, URLs or names).');
      }
      const data = await sidecarFetch('/youtube/competitors', { channels: args.channels });
      const lines = (data.competitors || [])
        .map((c) => `${c.channel.title}: ${c.subscribers} subs, median ${c.median_views} views, ${c.outlier_count} outlier(s)`).join('\n');
      return { text: lines, data };
    }
    case 'youtube_trends': {
      const data = await sidecarFetch('/youtube/trends', {
        region: args.region || 'US', category_id: args.category_id, limit: args.limit,
      });
      const lines = (data.videos || []).slice(0, 15)
        .map((v) => `${v.views} views  ${v.title} (${v.channel_title})`).join('\n');
      return { text: `Trending in ${data.region}:\n${lines}`, data };
    }
    case 'memory_search':
    case 'memory_add':
    case 'memory_list':
    case 'memory_forget':
    case 'memory_graph':
    case 'memory_consolidate':
    case 'memory_benchmark': {
      // Agent Memory lives in the LocalBotz sidecar (local SQLite).
      const data = await sidecarFetch('/memory/mcp', { tool: name, args });
      let text;
      if (name === 'memory_search') {
        text = (data.results || []).length
          ? `Method: ${data.method}\n` + data.results.map((m) => `- [${m.kind}/${m.scope}] ${m.title}: ${m.content} (id ${m.id})`).join('\n')
          : 'No memories match.';
      } else if (name === 'memory_list') {
        text = (data.memories || []).length
          ? data.memories.map((m) => `- [${m.kind}/${m.scope}] ${m.title} (id ${m.id})`).join('\n')
          : 'No memories stored yet.';
      } else if (name === 'memory_add') {
        text = data.note || JSON.stringify(data, null, 2);
      } else if (name === 'memory_graph') {
        const ents = (data.entities || []).map((e) => e.name).join(', ');
        text = `Entities: ${ents || 'none'}\nEdges: ${(data.edges || []).length}` +
          ((data.memories || []).length
            ? '\n' + data.memories.map((m) => `- ${m.title}: ${m.content}`).join('\n') : '');
      } else if (name === 'memory_consolidate') {
        text = `${data.dry_run ? 'Dry run' : 'Applied'}: examined ${data.examined}, ` +
          `${(data.actions || []).length} action(s) ${JSON.stringify(data.counts || {})}` +
          (data.note ? `\n${data.note}` : '');
      } else if (name === 'memory_benchmark') {
        text = `Hit rate@${data.k}: ${Math.round((data.hit_rate_at_k || 0) * 100)}% ` +
          `(${data.hits}/${data.total}), mean latency ${data.mean_latency_ms} ms.`;
      } else {
        text = data.needs_approval
          ? `${data.note}\nWould delete: [${data.memory.kind}/${data.memory.scope}] ${data.memory.title}: ${data.memory.content}`
          : (data.deleted ? `Forgotten (id ${data.id}).` : 'Nothing deleted.');
      }
      return { text, data };
    }
    case 'skills_list':
    case 'skills_get': {
      const data = await sidecarFetch('/skills-manager/mcp', { tool: name, args });
      const text = name === 'skills_list'
        ? ((data.skills || []).length
          ? data.skills.map((sk) => `- ${sk.name} v${sk.version} (${sk.type}): ${sk.description}`).join('\n')
          : 'No enabled skills installed.')
        : (data.content || JSON.stringify(data, null, 2));
      return { text, data };
    }
    case 'youtube_transcript': {
      if (!args.video) throw new Error('video is required (YouTube URL or video id).');
      const data = await sidecarFetch('/youtube/transcript', { video: args.video, language: args.language });
      return { text: data.text || JSON.stringify(data, null, 2), data };
    }
    case 'feedback_list':
    case 'feedback_get': {
      const data = await sidecarFetch('/feedback/mcp', { tool: name, args });
      const text = name === 'feedback_list'
        ? ((data.sheets || []).length
          ? data.sheets.map((sh) => `- ${sh.title} (${sh.page_count} pages, ${sh.annotation_count} annotations, ${sh.pending_pages} pending, ${sh.changed_pages} changed) id ${sh.id}`).join('\n')
          : 'No feedback sheets yet.')
        : JSON.stringify(data, null, 2);
      return { text, data };
    }
    case 'track_log':
    case 'track_query': {
      const data = await sidecarFetch('/track/mcp', { tool: name, args });
      const text = data.needs_confirm
        ? `Confirm before saving: ${data.proposal.tracker_name || data.proposal.tracker_id} ${data.proposal.value} (${data.proposal.note || ''}). ${data.note}`
        : data.entry
          ? `Logged ${data.entry.tracker_id}: ${data.entry.value} on ${data.entry.date}.`
          : (data.answer || JSON.stringify(data, null, 2));
      return { text, data };
    }
    case 'employee_list': {
      const q = args.department ? `?department=${encodeURIComponent(args.department)}` : '';
      const data = await sidecarFetch(`/employees/list${q}`, null, 'GET');
      const text = (data.employees || []).length
        ? data.employees.map((e) => `- @${e.handle} ${e.name} — ${e.role} (${e.department}, ${e.model}, ${e.tasks_open} open)`).join('\n')
        : 'No AI Employees yet. Create one in LocalBotz → AI Employees.';
      return { text, data };
    }
    case 'task_create': {
      if (!args.employee || !args.prompt) throw new Error('employee and prompt are required.');
      const data = await sidecarFetch('/employees/task/create', {
        employee: args.employee, prompt: args.prompt,
        type: args.type || 'general', background: !!args.background });
      const t = data.task;
      return { text: `${t.code} @${t.employee} [${t.status}]\n${t.answer || t.error || 'Queued — use task_wait.'}`, data };
    }
    case 'task_wait': {
      if (!args.code) throw new Error('code is required.');
      const data = await sidecarFetch(
        `/employees/task?code=${encodeURIComponent(args.code)}&wait=${Number(args.timeout) || 120}`,
        null, 'GET');
      const t = data.task;
      return { text: `${t.code} @${t.employee} [${t.status}]\n${t.answer || t.error || ''}`, data };
    }
    case 'task_reply': {
      if (!args.code || !args.message) throw new Error('code and message are required.');
      const data = await sidecarFetch('/employees/task/reply',
        { code: args.code, message: args.message });
      const t = data.task;
      return { text: `${t.code} @${t.employee} [${t.status}]\n${t.answer || t.error || ''}`, data };
    }
    case 'employee_set_model': {
      if (!args.employee || !args.model) throw new Error('employee and model are required.');
      const data = await sidecarFetch('/employees/set-model',
        { handle: args.employee, model: args.model });
      const e = data.employee;
      return { text: `@${e.handle} now runs on ${e.model}. Identity, memory, skills and history kept.`, data };
    }
    case 'builtin_tools_list': {
      const q = args.agent ? `?agent=${encodeURIComponent(args.agent)}` : '';
      const data = await sidecarFetch(`/builtin-tools/list${q}`, null, 'GET');
      const text = (data.tools || []).map((t) =>
        `${t.icon} ${t.name} (${t.id}) [${t.enabled ? t.permission : 'off'}] used ${t.usage_count}x — actions: ${t.actions.map((a) => a.name).join(', ')}`).join('\n');
      return { text, data };
    }
    case 'builtin_tool_call': {
      if (!args.tool || !args.action) throw new Error('tool and action are required.');
      const data = await sidecarFetch('/builtin-tools/call', {
        agent: args.agent || 'localbotz', tool: args.tool,
        action: args.action, args: args.args || {} });
      const text = data.status === 'needs_approval'
        ? `${data.message} Approval ${data.approval_id} is waiting in LocalBotz → Built-in Tools.`
        : JSON.stringify(data.result, null, 2);
      return { text, data };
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
