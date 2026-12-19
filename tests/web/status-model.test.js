// Run with: node --test tests/web/status-model.test.js  (also run from pytest by tests/test_web_model.py)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const M = require(path.join(__dirname, "..", "..", "src", "regionpulse", "web", "status-model.js"));

const body = (aggregate, region = "region-a") => ({
  schema_version: 1, aggregate, served_region: region, generated_at: "2026-12-17T10:00:00Z",
  services: [{ service: "checkout-api", status: aggregate, observations: [
    { producer_region: "region-a", state: "FRESH", effective: aggregate, age_s: 12 }] }]
});

test("T10A: first-load failure shows unavailable, never healthy", () => {
  const s = M.applyResult(M.createModel(), 0, { ok: false, error: "timeout" });
  const v = M.view(s, 0);
  assert.equal(v.mode, "unavailable");
  assert.equal(v.cards.length, 0);
  assert.ok(!/operational/i.test(v.banner + v.detail));
});

test("T10B: failed refresh keeps last snapshot, marked STALE with its age", () => {
  let s = M.applyResult(M.createModel(), 1000, { ok: true, body: body("OPERATIONAL") });
  assert.equal(M.view(s, 1000).mode, "live");
  s = M.applyResult(s, 31000, { ok: false, error: "http_503" });
  const v = M.view(s, 31000);
  assert.equal(v.mode, "stale");
  assert.equal(v.ageSeconds, 30);
  assert.match(v.banner, /^STALE/);
  assert.match(v.detail, /30s old/);
});

test("T10C: recovers through the other region and clears STALE", () => {
  let s = M.applyResult(M.createModel(), 0, { ok: true, body: body("OPERATIONAL") });
  s = M.applyResult(s, 5000, { ok: false, error: "http_502" });
  s = M.applyResult(s, 10000, { ok: true, body: body("DEGRADED", "region-b") });
  const v = M.view(s, 10000);
  assert.equal(v.mode, "live");
  assert.equal(v.servedRegion, "region-b");
  assert.equal(v.aggregate, "DEGRADED");
});

test("malformed 200 is a failure, not a new snapshot", () => {
  let s = M.applyResult(M.createModel(), 0, { ok: true, body: body("OPERATIONAL") });
  s = M.applyResult(s, 5000, { ok: true, body: { aggregate: "OPERATIONAL" } });
  assert.equal(M.view(s, 5000).mode, "stale");
  assert.equal(s.lastError, "malformed response");
  assert.equal(M.validBody({ ...body("OPERATIONAL"), aggregate: "FINE" }), false);
});

test("backoff grows and is capped", () => {
  const mid = () => 0.5;
  assert.equal(M.nextDelayMs(0, 30000, 60000, mid), 30000);
  assert.equal(M.nextDelayMs(1, 30000, 60000, mid), 60000);
  assert.equal(M.nextDelayMs(5, 30000, 60000, () => 1), 60000);
});
