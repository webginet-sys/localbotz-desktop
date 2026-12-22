'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { DEFAULT_MASKING } = require('./masking');
const { seedProfiles } = require('./gateway');

// JSON store with atomic writes (write temp file, fsync, rename).
// Migration path: move providers/hubKeys/usage to SQLite (better-sqlite3 or
// node:sqlite) once log volume or concurrent office use outgrows JSON.
const DEFAULT_STATE = {
  version: 1,
  admin: null, // { passwordHash, createdAt }
  providers: [], // { id, name, type, baseUrl, apiKeyEnc|null, enabled, createdAt, health, priceInputPer1M, priceOutputPer1M }
  hubKeys: [], // { id, name, role, keyHash, prefix, monthlyRequestBudget, allowedAliases, enabled, expiresAt, createdAt }
  aliases: {
    'hub-cheap': [],
    'hub-fast': [],
    'hub-quality': [],
  },
  usage: [], // capped, newest last
  jobs: [], // persistent job queue, capped, newest last
  // Phase 2A gateway state:
  routingGroups: [], // [{ id, name, strategy, members: [{providerId, model}], cursor, createdAt }]
  aliasGroups: {}, // { alias: groupId } — group assignment beats alias routes
  profiles: seedProfiles(), // [{ id, name, description, aliasGroups, aliases, builtin? }]
  activeProfileId: null,
  maskingLog: [], // capped 200, { ts, kind, length, firstChars, action, alias, hubKeyName } — never values
  license: null, // { key, activatedAt, deviceFingerprint } — key is signed by Webginet; see src/license.js
  trialStartedAt: null, // ISO string, set on first run (14-day trial)
  settings: {
    cooldownSeconds: 60, jobStallMinutes: 10, networkAccess: false,
    bindAddress: '127.0.0.1', requireApiKey: true, remoteWebInterface: false,
    masking: structuredClone(DEFAULT_MASKING),
  },
};

class Store {
  constructor(dataDir) {
    this.dataDir = dataDir;
    fs.mkdirSync(dataDir, { recursive: true });
    this.file = path.join(dataDir, 'store.json');
    if (fs.existsSync(this.file)) {
      const parsed = JSON.parse(fs.readFileSync(this.file, 'utf8'));
      this.state = { ...structuredClone(DEFAULT_STATE), ...parsed };
      this.state.settings = { ...DEFAULT_STATE.settings, ...(parsed.settings || {}) };
      // Deep-merge masking so older stores gain new kinds/modes.
      const savedMasking = (parsed.settings && parsed.settings.masking) || {};
      this.state.settings.masking = {
        ...structuredClone(DEFAULT_MASKING), ...savedMasking,
        modes: { ...DEFAULT_MASKING.modes, ...(savedMasking.modes || {}) },
      };
      this.state.aliases = { ...structuredClone(DEFAULT_STATE.aliases), ...(parsed.aliases || {}) };
      if (!Array.isArray(this.state.jobs)) this.state.jobs = [];
      if (!Array.isArray(this.state.usage)) this.state.usage = [];
      if (!Array.isArray(this.state.routingGroups)) this.state.routingGroups = [];
      if (!this.state.aliasGroups || typeof this.state.aliasGroups !== 'object'
        || Array.isArray(this.state.aliasGroups)) this.state.aliasGroups = {};
      // Seed built-in profiles only when the key is absent (upgrade);
      // an explicitly emptied list stays empty.
      if (!Array.isArray(parsed.profiles)) this.state.profiles = seedProfiles();
      if (this.state.activeProfileId === undefined) this.state.activeProfileId = null;
      if (!Array.isArray(this.state.maskingLog)) this.state.maskingLog = [];
    } else {
      this.state = structuredClone(DEFAULT_STATE);
      this.save();
    }
  }

  save() {
    const tmp = `${this.file}.tmp-${process.pid}`;
    const fd = fs.openSync(tmp, 'w', 0o600);
    try {
      fs.writeSync(fd, JSON.stringify(this.state, null, 2));
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    fs.renameSync(tmp, this.file);
    try { fs.chmodSync(this.file, 0o600); } catch { /* best effort */ }
  }

  addUsage(entry) {
    this.state.usage.push(entry);
    if (this.state.usage.length > 2000) {
      this.state.usage = this.state.usage.slice(-2000);
    }
    this.save();
  }
}

module.exports = { Store, DEFAULT_STATE };
