/* RegionPulse status page model (RP-C010). Pure functions, no DOM, so they run in Node tests.
 * Rules: keep the last good snapshot in memory; after a failed refresh mark it STALE with its age;
 * on a first-load failure show UNAVAILABLE with no service cards; never turn a failure into "healthy". */
(function (root) {
  "use strict";
  var AGGREGATES = ["OPERATIONAL", "DEGRADED", "UNAVAILABLE", "UNKNOWN"];
  var LABELS = {
    OPERATIONAL: "All systems operational",
    DEGRADED: "Some services are failing",
    UNAVAILABLE: "Services are unavailable",
    UNKNOWN: "Status unknown: some evidence is missing or stale"
  };

  function validBody(b) {
    return !!b && typeof b === "object" && b.schema_version === 1 &&
      AGGREGATES.indexOf(b.aggregate) >= 0 && Array.isArray(b.services) &&
      typeof b.served_region === "string" && typeof b.generated_at === "string";
  }

  function createModel() {
    return { snapshot: null, fetchedAt: null, lastError: null, failures: 0 };
  }

  function applyResult(state, now, result) {
    var next = { snapshot: state.snapshot, fetchedAt: state.fetchedAt, lastError: null, failures: state.failures };
    if (result && result.ok && validBody(result.body)) {
      next.snapshot = result.body;
      next.fetchedAt = now;
      next.failures = 0;
    } else {
      next.lastError = (result && result.ok) ? "malformed response" : ((result && result.error) || "request failed");
      next.failures = state.failures + 1;
    }
    return next;
  }

  function view(state, now) {
    if (!state.snapshot) {
      if (state.lastError) {
        return { mode: "unavailable", banner: "Status unavailable",
          detail: "Could not load status (" + state.lastError + "). No data is shown rather than a guess.",
          cards: [], ageSeconds: null };
      }
      return { mode: "loading", banner: "Loading status", detail: "", cards: [], ageSeconds: null };
    }
    var age = Math.max(0, Math.floor((now - state.fetchedAt) / 1000));
    var s = state.snapshot;
    var cards = s.services.map(function (svc) {
      return {
        service: String(svc.service),
        status: String(svc.status),
        observations: (svc.observations || []).map(function (o) {
          return { region: String(o.producer_region), state: String(o.state), effective: String(o.effective),
            age: (o.age_s === null || o.age_s === undefined) ? null : Number(o.age_s) };
        })
      };
    });
    if (state.lastError) {
      return { mode: "stale", aggregate: s.aggregate,
        banner: "STALE: last known status was \u201c" + LABELS[s.aggregate] + "\u201d",
        detail: "Refresh failed (" + state.lastError + "). Showing a snapshot from " + s.served_region +
          " that is " + age + "s old. It may no longer be true.",
        cards: cards, ageSeconds: age, servedRegion: s.served_region };
    }
    return { mode: "live", aggregate: s.aggregate, banner: LABELS[s.aggregate],
      detail: "Served by " + s.served_region + ".", cards: cards, ageSeconds: age, servedRegion: s.served_region };
  }

  function nextDelayMs(failures, baseMs, maxMs, rand) {
    var r = (typeof rand === "function") ? rand() : Math.random();
    var raw = failures > 0 ? Math.min(maxMs, baseMs * Math.pow(2, failures)) : baseMs;
    var jitter = 1 + (r * 0.2 - 0.1); /* +-10% */
    return Math.min(maxMs, Math.round(raw * jitter));
  }

  var api = { createModel: createModel, applyResult: applyResult, view: view, nextDelayMs: nextDelayMs,
    validBody: validBody, LABELS: LABELS };
  if (typeof module !== "undefined" && module.exports) { module.exports = api; } else { root.RegionPulseModel = api; }
})(this);
