/**
 * Unit tests for 3D Office data mapping (src/lib/office3d.ts).
 * Run: node scripts/test-office3d.mjs   (Node 22+ type stripping)
 * Webginet Team original.
 */
import assert from "node:assert/strict";
import {
  assignSpots,
  avatarStatus,
  buildContacts,
  buildDeals,
  buildTeam,
  deskPosition,
  pipelineTotals,
  quoteStage,
  saleStage,
  stageToStatus,
  walkPath,
} from "../src/lib/office3d.ts";

const now = new Date("2026-12-22T10:30:00");
const meetings = [{
  id: "m1", title: "Client review", starts_at: "2026-12-22T10:00:00",
  ends_at: "2026-12-22T11:00:00", attendees: ["Sara"], location: "", agenda: "",
  notes: "", reminder_minutes: 30, action_items: [], client: "Acme", goal_id: null,
}];
const tasks = [
  { id: "t1", title: "Call supplier", status: "in_progress", type: "call", assignee: "Omar", priority: "high", description: "", due_date: null, client: "Acme", goal_id: null, meeting_id: null },
  { id: "t2", title: "Prepare quote", status: "in_progress", type: "task", assignee: "Lena", priority: "normal", description: "", due_date: null, client: "", goal_id: null, meeting_id: null },
  { id: "t3", title: "Old task", status: "done", type: "task", assignee: "Sara", priority: "low", description: "", due_date: null, client: "", goal_id: null, meeting_id: null },
];

// Avatar status logic
assert.equal(avatarStatus("Sara", true, meetings, tasks, now).status, "meeting");
assert.equal(avatarStatus("Omar", true, meetings, tasks, now).status, "call");
assert.equal(avatarStatus("Lena", true, meetings, tasks, now).status, "busy");
assert.equal(avatarStatus("Nobody", true, meetings, tasks, now).status, "idle");
assert.equal(avatarStatus("Sara", false, meetings, tasks, now).status, "offline");

// Team building: hub keys + named people, deduped
const keys = [{
  id: "k1", name: "Coder Agent", role: "coder", prefix: "lb_…", enabled: true,
  monthlyRequestBudget: null, allowedAliases: [], expiresAt: null, requestsThisMonth: 12,
  month: { requests: 12, tokens: 100, errors: 1, estimatedCostUsd: 0 },
}];
const team = buildTeam(keys, meetings, tasks, [], now);
assert.equal(team.find((m) => m.name === "Coder Agent")?.kind, "agent");
assert.equal(team.find((m) => m.name === "Sara")?.zone, "meeting");
assert.equal(team.filter((m) => m.name === "Sara").length, 1);

// Pipeline mapping + drag write-back statuses
assert.equal(quoteStage("draft"), "lead");
assert.equal(quoteStage("sent"), "quoted");
assert.equal(quoteStage("accepted"), "won");
assert.equal(saleStage("negotiation"), "negotiation");
assert.equal(stageToStatus("quotation", "won"), "accepted");
assert.equal(stageToStatus("sale", "lost"), "lost");

const quotes = [{ id: "q1", number: "QT-1", status: "sent", title: "CCTV", client_company: "Acme", client_name: "", currency: "QAR", total: 5000 }];
const sales = [{ id: "s1", client: "Acme", item: "Support", amount: 1000, currency: "QAR", status: "won", salesperson: "Sara", date: null, document_id: null, notes: "" }];
const deals = buildDeals(quotes, sales);
assert.equal(deals.length, 2);
const totals = pipelineTotals(deals);
assert.equal(totals.quoted.value, 5000);
assert.equal(totals.won.count, 1);

// Contacts aggregation
const invoices = [{ id: "i1", client_company: "Acme", client_name: "", currency: "QAR", balance: 250 }];
const contacts = buildContacts(quotes, invoices, sales, tasks, meetings);
assert.equal(contacts[0].name, "Acme");
assert.equal(contacts[0].value, 6000);
assert.equal(contacts[0].unpaid, 250);
assert.equal(contacts[0].meetings, 1);

// Scene layout + paths
assert.deepEqual(deskPosition(0), { x: -6.6, z: -2.6 });
const spots = assignSpots(team);
assert.equal(spots.size, team.length);
const path = walkPath({ x: -9, z: 1.9 }, { x: 6.2, z: -3.4 });
assert.equal(path[path.length - 1].x, 6.2);
assert.ok(path.length >= 2);
assert.deepEqual(walkPath({ x: 1, z: 1 }, { x: 1, z: 1 }), [{ x: 1, z: 1 }]);

console.log("office3d: all tests passed");
