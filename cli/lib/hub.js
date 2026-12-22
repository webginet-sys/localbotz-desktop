/*
 * LocalBotz CLI — hub client.
 * Talks to the LocalBotz hub's OpenAI-compatible API on your own
 * machine (official provider APIs and local models only, routed by
 * the hub). Original implementation by the Webginet Team.
 *
 * Keys come from the environment only and are never hardcoded,
 * printed, or written to disk by this CLI.
 */

import { DEFAULT_HUB_URL } from './args.js';

export class HubError extends Error {
  constructor(message, { status = null, code = null } = {}) {
    super(message);
    this.name = 'HubError';
    this.status = status;
    this.code = code;
  }
}

export function resolveHubConfig({ env = process.env, urlOverride = undefined } = {}) {
  const baseUrl = String(urlOverride || env.LOCALBOTZ_HUB_URL || DEFAULT_HUB_URL).replace(/\/+$/, '');
  return {
    baseUrl,
    hubKey: env.LOCALBOTZ_HUB_KEY || '',
    adminToken: env.LOCALBOTZ_HUB_TOKEN || '',
  };
}

export function requireHubKey(config) {
  if (!config.hubKey) {
    throw new HubError(
      'No hub key set. Create a hub key in the LocalBotz app ' +
        '(Hub page → hub keys), then set it in your environment:\n' +
        '  PowerShell:  $env:LOCALBOTZ_HUB_KEY = "<your hub key>"\n' +
        '  bash/zsh:    export LOCALBOTZ_HUB_KEY="<your hub key>"\n' +
        'The key stays on your machine; never hardcode it in shared scripts.',
    );
  }
}

/**
 * Create a hub client. fetchImpl is injectable for tests.
 */
export function createHubClient({ baseUrl, hubKey = '', adminToken = '', fetchImpl = fetch } = {}) {
  if (!baseUrl) throw new HubError('Missing hub base URL.');
  const root = String(baseUrl).replace(/\/+$/, '');

  async function request(pathname, { method = 'GET', body = undefined, token = hubKey } = {}) {
    let res;
    try {
      res = await fetchImpl(`${root}${pathname}`, {
        method,
        headers: {
          ...(token ? { authorization: `Bearer ${token}` } : {}),
          ...(body !== undefined ? { 'content-type': 'application/json' } : {}),
        },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      });
    } catch (err) {
      throw new HubError(
        `Cannot reach the LocalBotz hub at ${root} (${err?.cause?.code || err?.message || 'network error'}).\n` +
          'Is LocalBotz running? Start the app, or point LOCALBOTZ_HUB_URL ' +
          'at the hub address shown in the app.',
      );
    }

    const text = await res.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = null;
      }
    }
    if (!res.ok) {
      const apiMessage =
        data?.error?.message || data?.message || text?.slice(0, 300) || res.statusText;
      const hint =
        res.status === 401
          ? '\nCheck that LOCALBOTZ_HUB_KEY is a current hub key from the LocalBotz app.'
          : res.status === 429
            ? '\nThe hub or provider rate-limited this request; wait a moment and retry.'
            : '';
      throw new HubError(`Hub request failed (HTTP ${res.status}): ${apiMessage}${hint}`, {
        status: res.status,
        code: data?.error?.code || null,
      });
    }
    return data;
  }

  return {
    baseUrl: root,

    /** GET /v1/models — aliases this hub key may use. */
    async models() {
      return request('/v1/models');
    },

    /** POST /v1/chat/completions — returns the assistant text. */
    async chat({ model = 'hub-fast', messages, temperature = undefined } = {}) {
      const data = await request('/v1/chat/completions', {
        method: 'POST',
        body: {
          model,
          messages,
          ...(temperature !== undefined ? { temperature } : {}),
        },
      });
      const content = data?.choices?.[0]?.message?.content;
      if (typeof content !== 'string' || content.length === 0) {
        throw new HubError('The hub replied without any message content. Try again, or pick another --model.');
      }
      return { content, raw: data };
    },

    /** GET /v1/usage — this hub key's own usage (no admin token needed). */
    async keyUsage() {
      return request('/v1/usage');
    },

    /** GET /api/admin/usage/analytics?range=today|all — admin only. */
    async usageAnalytics(range = 'today') {
      if (!adminToken) {
        throw new HubError(
          'Full usage analytics need a hub admin token in LOCALBOTZ_HUB_TOKEN. ' +
            'Without it, "localbotz usage" shows your own hub key\'s usage instead.',
        );
      }
      return request(`/api/admin/usage/analytics?range=${encodeURIComponent(range)}`, {
        token: adminToken,
      });
    },
  };
}
