/* RegionPulse status page (RP-C010). Talks only to the public API on the same origin. */
(function () {
  "use strict";
  var M = window.RegionPulseModel, H = window.RegionPulseHistory;
  var params = new URLSearchParams(window.location.search);
  var refreshS = parseInt(params.get("refresh") || "15", 10);
  if (!(refreshS >= 2 && refreshS <= 60)) { refreshS = 15; }
  var BARS = 60;
  var BASE = refreshS * 1000, MAX = 60000, TIMEOUT = 5000;
  var state = M.createModel();
  var histories = {}; /* service -> region -> history stream */
  var timer = null, lastAnnounced = "";

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined) { e.textContent = text; } /* textContent only: status text is never HTML */
    return e;
  }

  function fetchJson(path) {
    var ctrl = new AbortController();
    var t = setTimeout(function () { ctrl.abort(); }, TIMEOUT);
    return fetch(path, { signal: ctrl.signal, cache: "no-store", headers: { "Accept": "application/json" } })
      .then(function (r) {
        return r.json().then(function (b) { return { ok: r.status === 200, body: b, error: "HTTP " + r.status }; },
          function () { return { ok: false, error: "HTTP " + r.status }; });
      }, function (e) { return { ok: false, error: e && e.name === "AbortError" ? "timed out" : "network error" }; })
      .finally(function () { clearTimeout(t); });
  }

  function barStrip(stream, period, generatedAt) {
    var wrap = el("div", "strip");
    var bs = H.bars(stream, period, BARS, H.parseIso(generatedAt));
    var u = H.uptime(bs);
    var row = el("div", "bars");
    row.setAttribute("role", "img");
    row.setAttribute("aria-label", stream.producer_region + ": " + u.up + " up, " + u.down + " failed, " + u.gap +
      " missing of the last " + bs.length + " slots");
    bs.forEach(function (b) { var i = el("i", "bar " + b.state); i.title = b.label; row.appendChild(i); });
    wrap.appendChild(el("span", "strip-label", "from " + stream.producer_region));
    wrap.appendChild(row);
    wrap.appendChild(el("span", "strip-pct", H.formatRatio(u.ratio)));
    return wrap;
  }

  function loadHistories(services) {
    services.forEach(function (svc) {
      fetchJson("/v1/services/" + encodeURIComponent(svc) + "/history?limit=" + BARS).then(function (res) {
        if (res.ok && H.validHistory(res.body)) { histories[svc] = res.body; } else { delete histories[svc]; }
        render();
      });
    });
  }

  function renderCards(v) {
    var list = document.getElementById("services");
    list.replaceChildren();
    v.cards.forEach(function (c) {
      var card = el("li", "card status-" + c.status.toLowerCase());
      var head = el("div", "card-head");
      var a = el("a", "svc-link", c.service);
      a.href = "#/service/" + encodeURIComponent(c.service);
      var h = el("h3"); h.appendChild(a); head.appendChild(h);
      head.appendChild(el("span", "pill " + c.status.toLowerCase(), c.status));
      card.appendChild(head);
      var hist = histories[c.service];
      if (hist) {
        hist.streams.forEach(function (st) { card.appendChild(barStrip(st, hist.probe_period_s, hist.generated_at)); });
      } else {
        card.appendChild(el("p", "muted small", "History not loaded."));
      }
      var ul = el("ul", "obs");
      c.observations.forEach(function (o) {
        ul.appendChild(el("li", null, o.region + ": " + o.effective + " (" + o.state.toLowerCase() +
          (o.age === null ? ", no data" : ", " + o.age + "s old") + ")"));
      });
      card.appendChild(ul);
      list.appendChild(card);
    });
  }

  function renderDetail(svc) {
    document.getElementById("detail-h").textContent = svc;
    var body = document.getElementById("detail-body");
    body.replaceChildren();
    var hist = histories[svc];
    if (!hist) { body.appendChild(el("p", "muted", "History for this service could not be loaded.")); return; }
    hist.streams.forEach(function (st) {
      var sec = el("section", "region-panel");
      sec.appendChild(el("h3", null, "Observed from " + st.producer_region));
      sec.appendChild(barStrip(st, hist.probe_period_s, hist.generated_at));
      var gaps = st.gaps || [];
      sec.appendChild(el("p", "muted small", gaps.length ? gaps.length + " gap(s) in the schedule: " +
        gaps.map(function (g) { return g.from + " (" + g.missing_slots + " slot(s))"; }).join(", ") : "No gaps in this window."));
      var tbl = el("table", "slots");
      var thead = el("tr");
      ["Slot (UTC)", "Result", "Age"].forEach(function (t) { thead.appendChild(el("th", null, t)); });
      tbl.appendChild(thead);
      st.slots.slice(0, 15).forEach(function (s) {
        var tr = el("tr", s.ok ? "ok" : "bad");
        tr.appendChild(el("td", null, s.slot));
        tr.appendChild(el("td", null, s.result));
        tr.appendChild(el("td", null, s.age_s + "s"));
        tbl.appendChild(tr);
      });
      sec.appendChild(tbl);
      body.appendChild(sec);
    });
  }

  function render() {
    var v = M.view(state, Date.now());
    var banner = document.getElementById("banner");
    banner.className = "banner " + v.mode + (v.aggregate ? " agg-" + v.aggregate.toLowerCase() : "");
    document.getElementById("banner-text").textContent = v.banner;
    document.getElementById("banner-detail").textContent = v.detail;
    document.getElementById("fetched").textContent = state.fetchedAt
      ? new Date(state.fetchedAt).toISOString().replace(".000", "") + " (" + v.ageSeconds + "s ago)" : "never";
    document.getElementById("region").textContent = v.servedRegion || "-";
    var svc = H.serviceFromHash(window.location.hash);
    document.getElementById("overview").hidden = !!svc;
    document.getElementById("detail").hidden = !svc;
    if (svc) { renderDetail(svc); } else { renderCards(v); }
    if (v.banner !== lastAnnounced) {
      document.getElementById("announce").textContent = v.banner;
      lastAnnounced = v.banner;
    }
  }

  function renderIncidents(res) {
    var box = document.getElementById("incidents");
    box.replaceChildren();
    if (!res.ok) { box.appendChild(el("p", "muted", "Incident history could not be loaded; it may be incomplete.")); return; }
    if (!res.body.incidents.length) { box.appendChild(el("p", "muted", "No incident notices.")); return; }
    res.body.incidents.forEach(function (inc) {
      var art = el("article", "incident " + String(inc.state).toLowerCase());
      art.appendChild(el("h3", null, inc.incident_id + " - " + inc.state + (inc.complete ? "" : " (history incomplete on this replica)")));
      var ol = el("ol");
      inc.updates.forEach(function (u) { ol.appendChild(el("li", null, u.published_at + " [" + u.kind + "] " + u.message)); });
      art.appendChild(ol);
      box.appendChild(art);
    });
  }

  function cycle() {
    clearTimeout(timer);
    fetchJson("/v1/status").then(function (res) {
      state = M.applyResult(state, Date.now(), res);
      render();
      if (res.ok && state.snapshot) {
        loadHistories(state.snapshot.services.map(function (s) { return String(s.service); }));
        fetchJson("/v1/incidents?limit=5").then(renderIncidents);
      }
      timer = setTimeout(cycle, M.nextDelayMs(state.failures, BASE, MAX));
    });
  }

  document.getElementById("retry").addEventListener("click", cycle);
  window.addEventListener("hashchange", render);
  setInterval(render, 1000); /* keep the age counting up between refreshes */
  cycle();
})();
