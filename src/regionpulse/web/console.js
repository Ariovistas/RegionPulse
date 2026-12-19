/* RegionPulse operator console. Uses only the token-protected admin API on the same loopback origin.
 * The token lives in sessionStorage for this tab only; it is never put in a URL. */
(function () {
  "use strict";
  var TOKEN_KEY = "regionpulse.operator.token";
  var token = sessionStorage.getItem(TOKEN_KEY) || "";
  var timer = null;

  function $(id) { return document.getElementById(id); }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) { e.className = cls; }
    if (text !== undefined) { e.textContent = text; }
    return e;
  }
  function say(text, bad) { var m = $("msg"); m.textContent = text; m.className = "msg" + (bad ? " bad" : ""); }
  function iso(t) { return t ? new Date(t * 1000).toISOString().replace(".000", "") : "-"; }

  function api(method, path, body) {
    return fetch(path, { method: method, cache: "no-store", headers: { "x-regionpulse-operator": token,
      "content-type": "application/json" }, body: body ? JSON.stringify(body) : undefined })
      .then(function (r) { return r.json().then(function (b) { return { status: r.status, body: b }; }); });
  }

  function fill(select, values) {
    if (select.options.length) { return; }
    values.forEach(function (v) { var o = el("option", null, v); o.value = v; select.appendChild(o); });
  }

  function render(o) {
    $("app").hidden = false;
    $("answer").textContent = o.router_answer;
    var regions = o.regions.map(function (r) { return r.region; });
    fill($("target"), regions);
    fill($("restore-region"), regions);
    fill($("scenario"), Object.keys(o.scenarios));
    $("duration").max = o.max_experiment_s;
    $("scenario-help").textContent = o.scenarios[$("scenario").value] || "";
    $("alert-count").textContent = String(o.alerts.length);
    var al = $("alerts"); al.replaceChildren();
    o.alerts.forEach(function (a) { al.appendChild(el("li", "sev-" + a.severity, a.alert + " (" + a.key + "): " + a.state)); });
    if (!o.alerts.length) { al.appendChild(el("li", "muted", "No active alerts.")); }
    var rep = $("replication"); rep.replaceChildren();
    Object.keys(o.replication).forEach(function (k) {
      var x = o.replication[k];
      rep.appendChild(el("li", x.paused ? "warn" : null, k + ": " + (x.paused ? "PAUSED" : "flowing") + ", " + x.pending + " pending"));
    });
    var tb = $("regions").tBodies[0]; tb.replaceChildren();
    o.regions.forEach(function (r) {
      var tr = el("tr");
      [r.region, r.healthy ? "healthy" : "excluded", r.store_readable ? "readable" : "UNREADABLE", String(r.rows),
        Object.keys(r.heartbeat_age_s).map(function (p) {
          var a = r.heartbeat_age_s[p]; return p + " " + (a === null ? "none" : Math.round(a) + "s"); }).join(", "),
        (r.api_5xx_ratio_60s * 100).toFixed(0) + "%", String(r.conflicts)]
        .forEach(function (t, i) { tr.appendChild(el("td", i === 1 && !r.healthy ? "bad" : null, t)); });
      tb.appendChild(tr);
    });
    var eb = $("experiments").tBodies[0]; eb.replaceChildren();
    o.experiments.slice().reverse().forEach(function (e) {
      var tr = el("tr", "state-" + e.state.toLowerCase());
      [e.experiment_id, e.scenario, e.target_region, e.duration_s + "s", e.state,
        e.activation ? iso(e.activation.expires_at) : "-"].forEach(function (t) { tr.appendChild(el("td", null, t)); });
      var td = el("td");
      if (e.state === "DRAFT") { td.appendChild(button("Approve", function () { act(e, "approve"); })); }
      if (e.state === "APPROVED") { td.appendChild(button("Start", function () { act(e, "start"); })); }
      if (e.state === "RUNNING") { td.appendChild(button("Stop", function () { act(e, "stop"); }, "danger")); }
      tr.appendChild(td);
      eb.appendChild(tr);
    });
  }

  function button(text, fn, cls) { var b = el("button", cls, text); b.type = "button"; b.addEventListener("click", fn); return b; }

  var approvals = {};
  function act(e, what) {
    var body = what === "approve" ? { approver: "console-operator" } :
      (what === "start" ? { approval_digest: approvals[e.experiment_id] } : undefined);
    api("POST", "/operator/v1/experiments/" + e.experiment_id + "/" + what, body).then(function (res) {
      if (res.status >= 400) { say(res.body.detail || res.body.title, true); return; }
      if (what === "approve") { approvals[e.experiment_id] = res.body.approval.digest; }
      say(e.experiment_id + ": " + what + " OK");
      refresh();
    });
  }

  function refresh() {
    clearTimeout(timer);
    Promise.all([api("GET", "/operator/v1/overview"), api("GET", "/operator/v1/logs")]).then(function (r) {
      if (r[0].status === 403) { $("app").hidden = true; say("Token rejected.", true); return; }
      render(r[0].body);
      if ($("msg").textContent === "Connecting...") { say("Connected. Refreshing every 3 seconds."); }
      var lg = $("logs"); lg.replaceChildren();
      r[1].body.records.slice(-12).reverse().forEach(function (x) {
        lg.appendChild(el("li", "lvl-" + x.level, x.at + " " + x.event + (x.alert ? " " + x.alert : "")));
      });
      timer = setTimeout(refresh, 3000);
    }, function () { say("Admin API not reachable.", true); timer = setTimeout(refresh, 5000); });
  }

  $("login").addEventListener("submit", function (ev) {
    ev.preventDefault();
    token = $("token").value.trim();
    sessionStorage.setItem(TOKEN_KEY, token);
    $("token").value = "";
    say("Connecting...");
    refresh();
  });
  $("scenario").addEventListener("change", function () { refresh(); });
  $("draft").addEventListener("submit", function (ev) {
    ev.preventDefault();
    api("POST", "/operator/v1/experiments/draft", { scenario: $("scenario").value, target_region: $("target").value,
      duration_s: parseInt($("duration").value, 10) }).then(function (res) {
      if (res.status >= 400) { say(res.body.detail || res.body.title, true); return; }
      say(res.body.experiment_id + " drafted. Approve, then start it.");
      refresh();
    });
  });
  $("clear").addEventListener("click", function () {
    api("POST", "/operator/v1/faults/clear").then(function (res) { say("Cleared: " + (res.body.cleared.join(", ") || "nothing")); refresh(); });
  });
  $("restore").addEventListener("click", function () {
    $("restore-out").textContent = "Running...";
    api("POST", "/operator/v1/restore/rehearse", { region: $("restore-region").value }).then(function (res) {
      var r = res.body;
      $("restore-out").textContent = res.status >= 400 ? (r.detail || "failed") :
        (r.passed ? "PASSED" : "FAILED") + ": " + r.expected + " expected, " + r.missing_count + " missing, " +
        r.mismatched_count + " mismatched, original unchanged: " + r.original_unchanged + ", readers switched: " + r.readers_switched;
    });
  });
  if (token) { refresh(); }
})();
