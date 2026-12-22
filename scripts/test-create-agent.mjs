/**
 * Unit tests for Create Agent dialog logic
 * (src/lib/createAgent.ts): random names, handles, device
 * selection checks and plan gating.
 * Run: node scripts/test-create-agent.mjs  (Node 22+ type stripping)
 * Webginet Team original.
 */
import assert from "node:assert/strict";
import {
  AGENT_AVATARS,
  buildCreatePayload,
  checkDeviceSelection,
  DEVICE_OPTIONS,
  deviceRouteLabel,
  handleFromName,
  planAllowsCloudHost,
  randomAgentName,
} from "../src/lib/createAgent.ts";

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok - ${name}`);
};

check("avatars and device options match the dialog", () => {
  assert.ok(AGENT_AVATARS.length >= 8);
  assert.deepEqual(
    DEVICE_OPTIONS.map((o) => o.kind),
    ["auto", "cloud-sandbox", "cloud-host"],
  );
  assert.equal(DEVICE_OPTIONS[1].badge, "Free for now");
  assert.equal(DEVICE_OPTIONS[2].badge, "Pro and up");
});

check("random name avoids the current one", () => {
  assert.notEqual(randomAgentName("Margot", () => 0), "Margot");
  assert.equal(typeof randomAgentName("", () => 0.999), "string");
});

check("handle from name", () => {
  assert.equal(handleFromName("Margot"), "margot");
  assert.equal(handleFromName("Mary Jane Watson"), "mary-jane-watson");
  assert.equal(handleFromName("123 Bot"), "agent-123-bot");
  assert.ok(handleFromName("A").length >= 2);
});

check("plan gating for cloud host", () => {
  assert.equal(planAllowsCloudHost("free", "active"), false);
  assert.equal(planAllowsCloudHost("trial", "trial"), false);
  assert.equal(planAllowsCloudHost("pro", "active"), true);
  assert.equal(planAllowsCloudHost("team", "active"), true);
  assert.equal(planAllowsCloudHost("pro", "expired"), false);
});

const ctx = {
  plan: "free",
  licenseStatus: "active",
  cloudSandboxUrl: "",
  hostIds: ["host_1"],
  installedCliIds: ["claude-code", "codex"],
};

check("device selection checks are honest", () => {
  assert.equal(checkDeviceSelection({ kind: "auto" }, ctx).ok, true);
  const sandbox = checkDeviceSelection(
    { kind: "cloud-sandbox" }, ctx);
  assert.equal(sandbox.ok, false);
  assert.match(sandbox.reason, /not set up/);
  assert.equal(
    checkDeviceSelection(
      { kind: "cloud-sandbox" },
      { ...ctx, cloudSandboxUrl: "https://vps.example" },
    ).ok,
    true,
  );
  const locked = checkDeviceSelection(
    { kind: "cloud-host", hostId: "host_1" }, ctx);
  assert.equal(locked.ok, false);
  assert.match(locked.reason, /Pro or Team/);
  assert.equal(
    checkDeviceSelection(
      { kind: "cloud-host", hostId: "host_1" },
      { ...ctx, plan: "pro" },
    ).ok,
    true,
  );
  assert.equal(
    checkDeviceSelection(
      { kind: "cloud-host", hostId: "nope" },
      { ...ctx, plan: "pro" },
    ).ok,
    false,
  );
  assert.equal(
    checkDeviceSelection(
      { kind: "cli", cliAgent: "claude-code" }, ctx).ok,
    true,
  );
  assert.equal(
    checkDeviceSelection(
      { kind: "cli", cliAgent: "not-installed" }, ctx).ok,
    false,
  );
});

check("create payload carries avatar, device and plan", () => {
  const payload = buildCreatePayload({
    name: "Margot",
    avatar: AGENT_AVATARS[0],
    device: { kind: "cloud-host", hostId: "host_1" },
    plan: "Pro",
  });
  assert.equal(payload.handle, "margot");
  assert.equal(payload.avatar.emoji, AGENT_AVATARS[0].emoji);
  assert.equal(payload.device.kind, "cloud-host");
  assert.equal(payload.device.host_id, "host_1");
  assert.equal(payload.plan, "pro");
  assert.match(deviceRouteLabel({ kind: "cloud-host" }),
    /persistent/);
});

console.log(`\n${passed} checks passed`);
