/* RegionPulse service-history model (status page detail + uptime bars). Pure functions, no DOM.
 * Rules: one bar per scheduled slot, oldest first. A slot with no observation is a GAP (grey), never
 * a success. Uptime is S/(S+F) over observed slots, reported with how many slots were missing. */
(function (root) {
  "use strict";

  function validHistory(b) {
    return !!b && typeof b === "object" && b.schema_version === 1 && Array.isArray(b.streams) &&
      typeof b.probe_period_s === "number" && b.probe_period_s > 0;
  }

  function parseIso(s) {
    var t = Date.parse(s);
    return isNaN(t) ? null : Math.floor(t / 1000);
  }

  /* Build `count` bars ending at the newest slot of the stream. When `nowEpoch` is given the strip runs
   * up to the last completed slot before it, so a writer that stopped shows trailing gaps. */
  function bars(stream, periodS, count, nowEpoch) {
    var bySlot = {};
    var newest = null;
    (stream.slots || []).forEach(function (s) {
      var e = parseIso(s.slot);
      if (e === null) { return; }
      bySlot[e] = s;
      if (newest === null || e > newest) { newest = e; }
    });
    var end = newest;
    if (typeof nowEpoch === "number") {
      var lastComplete = Math.floor(nowEpoch / periodS) * periodS - periodS;
      end = (newest === null) ? lastComplete : Math.max(newest, lastComplete);
    }
    var out = [];
    if (end === null) { return out; }
    for (var i = count - 1; i >= 0; i--) {
      var e2 = end - i * periodS;
      var s2 = bySlot[e2];
      out.push({ epoch: e2, state: s2 ? (s2.ok ? "up" : "down") : "gap",
        label: new Date(e2 * 1000).toISOString().replace(".000", "") + (s2 ? " " + s2.result : " no observation") });
    }
    return out;
  }

  function uptime(barsList) {
    var up = 0, down = 0, gap = 0;
    barsList.forEach(function (b) { if (b.state === "up") { up++; } else if (b.state === "down") { down++; } else { gap++; } });
    return { up: up, down: down, gap: gap, ratio: (up + down) ? up / (up + down) : null };
  }

  function formatRatio(r) {
    if (r === null) { return "no data"; }
    var pct = r * 100;
    return (pct === 100 ? "100" : pct.toFixed(pct >= 99 ? 2 : 1)) + "%";
  }

  function serviceFromHash(hash) {
    var m = /^#\/service\/([a-z0-9-]{1,40})$/.exec(hash || "");
    return m ? m[1] : null;
  }

  var api = { parseIso: parseIso, validHistory: validHistory, bars: bars, uptime: uptime, formatRatio: formatRatio,
    serviceFromHash: serviceFromHash };
  if (typeof module !== "undefined" && module.exports) { module.exports = api; } else { root.RegionPulseHistory = api; }
})(this);
