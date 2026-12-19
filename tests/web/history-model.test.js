// Run with: node --test tests/web/history-model.test.js  (also run from pytest by tests/test_web_model.py)
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const H = require(path.join(__dirname, "..", "..", "src", "regionpulse", "web", "history-model.js"));

const P = 60;
const T0 = Date.parse("2026-12-17T10:00:00Z") / 1000;
const iso = (e) => new Date(e * 1000).toISOString().replace(".000", "");
const slot = (e, ok = true) => ({ slot: iso(e), result: ok ? "success" : "failure", ok, age_s: 0 });

test("validHistory accepts the API shape and rejects junk", () => {
  assert.ok(H.validHistory({ schema_version: 1, streams: [], probe_period_s: 60 }));
  for (const bad of [null, {}, { schema_version: 2, streams: [], probe_period_s: 60 },
    { schema_version: 1, streams: "x", probe_period_s: 60 }, { schema_version: 1, streams: [], probe_period_s: 0 }]) {
    assert.equal(H.validHistory(bad), false);
  }
});

test("parseIso handles valid and invalid strings", () => {
  assert.equal(H.parseIso("2026-12-17T10:00:00Z"), T0);
  assert.equal(H.parseIso("not a date"), null);
});

test("bars are oldest first, one per slot, ending at the newest slot", () => {
  const b = H.bars({ slots: [slot(T0), slot(T0 - P), slot(T0 - 2 * P)] }, P, 3);
  assert.deepEqual(b.map((x) => x.epoch), [T0 - 2 * P, T0 - P, T0]);
  assert.ok(b.every((x) => x.state === "up"));
});

test("a missing slot is a gap, never a success", () => {
  const b = H.bars({ slots: [slot(T0), slot(T0 - 2 * P)] }, P, 3);
  assert.deepEqual(b.map((x) => x.state), ["up", "gap", "up"]);
  assert.match(b[1].label, /no observation/);
});

test("failures are down", () => {
  const b = H.bars({ slots: [slot(T0, false)] }, P, 1);
  assert.equal(b[0].state, "down");
});

test("a stopped writer shows trailing gaps up to now", () => {
  const now = T0 + 5 * P + 10;
  const b = H.bars({ slots: [slot(T0)] }, P, 6, now);
  assert.equal(b[b.length - 1].epoch, T0 + 4 * P);
  assert.deepEqual(b.map((x) => x.state), ["gap", "up", "gap", "gap", "gap", "gap"]);
});

test("an empty stream with now gives all gaps; without now gives nothing", () => {
  assert.equal(H.bars({ slots: [] }, P, 4).length, 0);
  const b = H.bars({ slots: [] }, P, 4, T0);
  assert.equal(b.length, 4);
  assert.ok(b.every((x) => x.state === "gap"));
});

test("malformed slot timestamps are ignored", () => {
  const b = H.bars({ slots: [{ slot: "garbage", ok: true, result: "success" }, slot(T0)] }, P, 2);
  assert.deepEqual(b.map((x) => x.state), ["gap", "up"]);
});

test("uptime counts observed slots only and reports gaps", () => {
  const u = H.uptime([{ state: "up" }, { state: "up" }, { state: "down" }, { state: "gap" }]);
  assert.deepEqual(u, { up: 2, down: 1, gap: 1, ratio: 2 / 3 });
  assert.equal(H.uptime([{ state: "gap" }]).ratio, null);
});

test("formatRatio never rounds a miss up to 100%", () => {
  assert.equal(H.formatRatio(null), "no data");
  assert.equal(H.formatRatio(1), "100%");
  assert.equal(H.formatRatio(0.99999), "100.00%");
  assert.equal(H.formatRatio(0.995), "99.50%");
  assert.equal(H.formatRatio(0.5), "50.0%");
});

test("serviceFromHash only accepts the detail route", () => {
  assert.equal(H.serviceFromHash("#/service/checkout-api"), "checkout-api");
  for (const bad of ["", "#/service/", "#/service/Bad", "#/service/a/b", "#/x/checkout-api",
    "#/service/" + "a".repeat(41), "#/service/<img>"]) {
    assert.equal(H.serviceFromHash(bad), null);
  }
});
