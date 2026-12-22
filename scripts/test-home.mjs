/**
 * Unit tests for Home logic (src/lib/home.ts): greeting, execution
 * environment selection/persistence, suggested agents, news bar.
 * Run: node scripts/test-home.mjs   (Node 22+ type stripping)
 * Webginet Team original.
 */
import assert from "node:assert/strict";
import {
  buildNewsItems,
  displayFirstName,
  greetingForHour,
  greetingLine,
  homeModelOptions,
  parseEnvSelection,
  planSuggestedAdd,
  resolveEnv,
  serializeEnvSelection,
  sessionModelFor,
  suggestedNotAdded,
  SUGGESTED_AGENTS,
} from "../src/lib/home.ts";

let passed = 0;
const check = (name, fn) => { fn(); passed += 1; console.log(`ok - ${name}`); };

// Greeting boundaries
check("greeting by hour", () => {
  assert.equal(greetingForHour(0), "Good morning");
  assert.equal(greetingForHour(11), "Good morning");
  assert.equal(greetingForHour(12), "Good afternoon");
  assert.equal(greetingForHour(17), "Good afternoon");
  assert.equal(greetingForHour(18), "Good evening");
  assert.equal(greetingForHour(23), "Good evening");
});

check("greeting uses profile name first", () => {
  const afternoon = new Date(2026, 11, 22, 15, 0);
  assert.equal(greetingLine(afternoon, "David Khan", "someone@x.com"),
    "Good afternoon, David.");
  assert.equal(greetingLine(new Date(2026, 11, 22, 9, 0), "", "david@webginet.com"),
    "Good morning, David.");
  assert.equal(greetingLine(new Date(2026, 11, 22, 20, 0), "", null),
    "Good evening.");
});

check("display name rejects ids", () => {
  assert.equal(displayFirstName("", "9f2ac41bd3e04a1f9c2d"), "");
  assert.equal(displayFirstName("  ", "12345"), "");
  assert.equal(displayFirstName("", "mary.ann@example.com"), "Mary");
});

// Environment persistence round-trip
check("env selection serialize/parse round-trip", () => {
  for (const sel of [
    { kind: "auto" }, { kind: "local" }, { kind: "cloud" },
    { kind: "ssh", hostId: "host-42" },
  ]) {
    assert.deepEqual(parseEnvSelection(serializeEnvSelection(sel)), sel);
  }
  assert.equal(serializeEnvSelection({ kind: "ssh" }), "auto");
  assert.deepEqual(parseEnvSelection("garbage"), { kind: "auto" });
  assert.deepEqual(parseEnvSelection(""), { kind: "auto" });
  assert.deepEqual(parseEnvSelection(null), { kind: "auto" });
  assert.deepEqual(parseEnvSelection("ssh:"), { kind: "auto" });
});

check("resolve env is honest about setup", () => {
  const hosts = [{ id: "h1", name: "Office VPS", host: "vps.example.com" }];
  assert.equal(resolveEnv({ kind: "auto" }, hosts, "").effective, "local");
  assert.equal(resolveEnv({ kind: "auto" }, hosts, "").ready, true);
  assert.equal(resolveEnv({ kind: "local" }, [], "").label, "This computer");

  const cloudOff = resolveEnv({ kind: "cloud" }, hosts, "");
  assert.equal(cloudOff.ready, false);
  assert.match(cloudOff.status, /not set up/);
  const cloudOn = resolveEnv({ kind: "cloud" }, hosts, "https://sb.example.com");
  assert.equal(cloudOn.ready, true);
  assert.match(cloudOn.status, /sb\.example\.com/);

  const ssh = resolveEnv({ kind: "ssh", hostId: "h1" }, hosts, "");
  assert.equal(ssh.ready, true);
  assert.equal(ssh.label, "Office VPS");
  assert.match(ssh.status, /approval/);
  const sshGone = resolveEnv({ kind: "ssh", hostId: "missing" }, hosts, "");
  assert.equal(sshGone.ready, false);
});

// Suggested agents
check("suggested agents filter existing handles", () => {
  assert.equal(suggestedNotAdded([]).length, SUGGESTED_AGENTS.length);
  const left = suggestedNotAdded(["sana", "KIAN"]);
  assert.deepEqual(left.map((t) => t.handle), ["ravi", "june"]);
});

check("plan suggested add creates checked, skips existing", () => {
  const plan = planSuggestedAdd(["sana", "ravi", "june"], ["ravi"]);
  assert.deepEqual(plan.create.map((t) => t.handle), ["sana", "june"]);
  assert.deepEqual(plan.skipped.map((t) => t.handle), ["ravi"]);
  const none = planSuggestedAdd([], []);
  assert.equal(none.create.length, 0);
  // Created payloads carry real employee fields.
  for (const t of plan.create) {
    assert.ok(t.name && t.role && t.department && t.model.startsWith("hub-"));
  }
});

// News bar
check("news from provider lists, dismissed filtered", () => {
  const items = buildNewsItems({
    aliasRoutes: [
      { alias: "hub-quality", providerId: "p1", model: "gpt-example-1" },
      { alias: "hub-fast", providerId: "p2", model: "gpt-example-1" },
      { alias: "hub-cheap", providerId: "p3", model: "mini-example" },
    ],
    ollamaModels: ["qwen-local", "mini-example"],
    updateVersion: "2.1.0",
    dismissedIds: ["hub-model:mini-example"],
  });
  assert.deepEqual(items.map((i) => i.id), [
    "update:2.1.0",
    "hub-model:gpt-example-1",
    "ollama-model:qwen-local",
  ]);
  assert.equal(items[1].model, "hub:hub-quality");
  assert.equal(items[1].actionLabel, "Try now");
  assert.equal(items[2].model, "ollama:qwen-local");
  assert.equal(items[0].model, null);
});

check("model options and session mapping", () => {
  const options = homeModelOptions(
    [{ id: "hub-fast", label: "Hub Fast", hint: "quick" }],
    ["qwen-local"],
  );
  assert.deepEqual(options.map((o) => o.value),
    ["auto", "hub:hub-fast", "ollama:qwen-local"]);
  assert.equal(sessionModelFor("auto"), "app-default");
  assert.equal(sessionModelFor("hub:hub-fast"), "hub:hub-fast");
  assert.equal(sessionModelFor(""), "app-default");
});

console.log(`\n${passed} home tests passed`);
