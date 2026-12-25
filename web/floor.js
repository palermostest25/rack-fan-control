// The page of a server whose fans are driven by minimums (floorserver.py): what it is doing and why, what
// can be asked of it for a while, and its profiles, schedule, checks and sensors.
let fl = null, flAt = 0;                         // /api/floor of the server on screen, and when it came
let flDraft = null, flDirty = false;             // its settings being edited
let flTab = "profiles", flProfile = null, flCurve = 0, flDrag = null, flRange = 3600;
const flPick = { target: 30, boost: 30, full: 10, override: 60 };  // minutes chosen for each request; null: until cancelled
let flPreview = null, flCommand = null;

const flAdmin = () => overview?.role === "admin";
const flAll = s => $$(`#v-floor ${s}`);
const flDeg = (v, d = 0) => v == null ? "—" : `${fmt(tv(v), d)} ${tu()}`;
const flPct = v => v == null ? "—" : `${+Number(v).toFixed(1)}%`;
const flWhen = t => new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
const flLeft = s => s >= 86400 ? `${Math.floor(s / 86400)} d ${Math.floor(s % 86400 / 3600)} h` : s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`
  : s >= 60 ? `${Math.floor(s / 60)} min ${String(Math.floor(s % 60)).padStart(2, "0")} s` : `${Math.floor(s)} s`;
const flAgo = t => { if (!t) return translate("never"); const s = Math.max(0, fl.now + (Date.now() / 1000 - flAt) - t); return s < 90 ? `${Math.round(s)} s ago` : s < 5400 ? `${Math.round(s / 60)} min ago` : flWhen(t); };

const FL_PHASES = {
  starting: ["", "Starting"], monitoring: ["ok", "Monitoring"], "dry run": ["warn", "Dry run"], active: ["ok", "Active"], testing: ["warn", "Testing"],
  handover: ["warn", "Handing back"], emergency: ["bad", "Emergency cooling"], failsafe: ["warn", "Failsafe"], degraded: ["bad", "Degraded"],
  reconnecting: ["warn", "Reconnecting"], security: ["bad", "Security stop"],
};
// for the cards and the sidebar (app.js)
function flStatus(x) {
  const [cls, text] = FL_PHASES[x.phase] || ["", "Starting"];
  return { cls, text: x.phase === "active" && x.confirmed != null ? `${x.profile || "Active"} · at least ${flPct(x.confirmed)}` : text };
}

// ---------------------------------------------------------------- data
async function flPost(path, body, done) {
  const r = await api(`/api/floor/${path}?server=${encodeURIComponent(route.id)}`, { ...body, id: Math.random().toString(36).slice(2) + Date.now() });
  if (!r.ok) { toast(await failure(r), true); return null; }
  const v = await r.json();
  flTake(v);
  if (done) toast(done);
  return v;
}

function flTake(v) {
  fl = v; flAt = Date.now() / 1000;
  if (!flDirty) { flDraft = structuredClone(v.config); if (!flDraft.profiles[flProfile]) flProfile = v.profile || flDraft.profile; }
  flRender();
}

async function pollFloor(id) {
  const r = await api("/api/floor?server=" + encodeURIComponent(id));
  if (!r.ok) throw new Error(r.status);
  const v = await r.json();
  if (route.view === "server" && route.id === id) flTake(v);
}

// ---------------------------------------------------------------- the page
function flRender() {
  if (!fl || !server) return;
  document.title = `${server.name} · Fan Control`;
  const mine = overview?.servers.find(x => x.id === server.id) || {}, away = !!mine.agent;
  $("#f-crumb").textContent = away ? mine.agent_name : server.driver_label;
  $("#f-name").textContent = server.name;
  $("#f-sub").textContent = [fl.model || server.model, fl.firmware, fl.security === false ? "security override off" : fl.security ? "security override ON" : ""].filter(Boolean).map(translate).join(" · ");
  $("#f-edit").hidden = away; $("#f-edit").href = "#/edit/" + encodeURIComponent(server.id);
  $("#f-own").hidden = !away;
  if (away) $("#f-own").href = `${mine.agent_url}/#/server/${encodeURIComponent(server.id.split("~")[1])}`;
  const [cls, text] = FL_PHASES[fl.phase] || ["", "Starting"];
  $("#f-phase").className = "status-pill " + ({ ok: "on", warn: "off", bad: "bad" }[cls] || "");
  $("#f-phase").textContent = text;
  flAll("#f-mode button").forEach(b => { b.setAttribute("aria-pressed", b.dataset.fmode === fl.mode); b.disabled = !flAdmin(); });
  flAlert(mine);
  flReadouts();
  flFans();
  flActive();
  flProfiles();
  flPanels();
  flChart();
  flTargetLimits();
}

function flAlert(mine) {
  const inlet = fl.inlet != null && fl.inlet >= fl.config.safety.inlet_alert;
  const a = mine.stale ? ["Offline", mine.error] : server.error ? ["Readings", server.error]
    : ["emergency", "failsafe", "degraded", "security", "reconnecting"].includes(fl.phase) ? [FL_PHASES[fl.phase][1], fl.phase_why]
    : fl.target?.unmet ? ["Target", `${fl.target.celsius}°C cannot be reached: the fans are at their most and it is still warmer`]
    : inlet ? ["Inlet air", `The air going in is ${fmt(fl.inlet)}°C. Fans cannot cool the room: check ventilation or air conditioning.`]
    : fl.left_raised ? ["Fans", `Raised minimums were left in place: ${fl.left_raised.why}`] : null;
  $("#f-alert").classList.toggle("show", !!a);
  if (a && $("#f-alert-msg").dataset.en !== a[1]) { $("#f-alert-title").textContent = a[0]; $("#f-alert-msg").textContent = a[1]; }
  $("#f-alert-msg").dataset.en = a ? a[1] : "";
}

function flReadouts() {
  const cpus = fl.cpus, limit = fl.config.safety.cpu_emergency;
  const duty = fl.fans.filter(f => f.pct != null).map(f => f.pct), avg = duty.length ? duty.reduce((a, b) => a + b) / duty.length : null;
  const drives = fl.readings.filter(r => r.kind === "storage" && r.quality === "ok").sort((a, b) => b.value - a.value)[0];
  const rpm = (server.sensors?.fans || []).map(f => f.rpm).filter(v => v != null);
  const t = fl.runtime.target, goal = fl.target, name = fl.config.profiles[fl.profile]?.name || "—";
  const cell = (label, value, sub, hot) => `<div class="ro"><div class="lbl">${translate(label)}</div><div class="v${hot ? " hot" : ""}">${value}</div><div class="sub">${sub}</div></div>`;
  const quality = r => r.quality === "ok" ? "" : ` (${translate(r.quality)})`;
  const next = fl.next ? `${translate("until")} ${flWhen(fl.next.t)}, ${translate("then")} ${esc(fl.config.profiles[fl.next.profile]?.name || "")}` : fl.runtime.override ? esc(translate("chosen by hand")) : esc(fl.entry || translate("no schedule change ahead"));
  const read = fl.links.read;
  setHTML($("#f-read"), [
    cell("Hottest CPU", unit(tv(fl.cpu), tu()), cpus.length > 1 ? cpus.map((c, i) => `#${i} <b>${c.value == null ? "—" : fmt(tv(c.value)) + "°"}</b>${quality(c)}`).join(" · ") : translate(cpus.length ? "one package" : "no reading"), fl.cpu != null && fl.cpu >= limit - 8),
    fl.kind === "board" ? cell("Hottest drive", unit(tv(drives?.value), tu()), esc(drives?.name || ""), drives && drives.value >= 55)
      : cell("Inlet air", unit(tv(fl.inlet), tu()), fl.watts == null ? "" : `${fmt(fl.watts)} W ${translate("power draw")}`, fl.inlet >= fl.config.safety.inlet_alert),
    cell("Fans now", unit(avg, "%"), rpm.length ? `${Math.min(...rpm)}–${Math.max(...rpm)} RPM` : `${fl.fans.length} ${translate("fans")}`),
    cell(fl.mode === "control" ? "Asked: at least" : "Would ask: at least", unit(fl.requested, "%"), fl.mode === "control" ? (fl.confirmed != null ? `${translate("confirmed")} ${flPct(fl.confirmed)}` : `<b class="bad">${translate("not confirmed")}</b>`) : translate("nothing is sent")),
    cell("Target", goal ? unit(tv(goal.celsius), tu()) : `<span class="none">${translate("none")}</span>`, goal ? (t?.left != null ? `<span data-until="${t.left}">${flLeft(t.left)}</span> ${translate("left")}` : translate(goal.from === "profile" ? "from the profile" : "until cancelled")) + (goal.extra ? `, +${fmt(goal.extra)}` : "") : translate("the profile decides")),
    cell("Profile", `<span class="word">${esc(name)}</span>`, next),
  ].join(""));
  const link = (ok, label, detail) => `<li class="${ok ? "ok" : ok == null ? "" : "bad"}"><span class="dot ${ok ? "ok" : ok == null ? "" : "bad"}"></span><b>${translate(label)}</b> ${detail}</li>`;
  $("#f-why").textContent = fl.reason ? `${fl.reason[0].toUpperCase()}${fl.reason.slice(1)}` : "Waiting for the first readings";
  setHTML($("#f-links"), [
    link(read.ok, "Read", `${esc(translate(read.how))}, ${esc(translate(flAgo(read.t)))}`),
    link(fl.links.send.ok ? true : fl.mode === "control" ? false : null, "Send", esc(fl.links.send.ok ? fl.links.send.how || "" : translate(fl.links.send.why || "off"))),
    link(fl.links.verify.ok, "Verify", fl.links.verify.last ? `${esc(translate(fl.links.verify.how))}, ${esc(translate(flAgo(fl.links.verify.t)))}` : esc(translate(fl.links.verify.how))),
  ].join(""));
}

function flFans() {
  const state = { register: "read back", duty: "seen in the fan", sent: "sent, not seen yet", unknown: "not confirmed", failed: "not followed" };
  $("#f-via").textContent = fl.fans_via || "no current reading";
  setHTML($("#f-fans"), fl.fans.map(f => {
    const min = f.minimum ?? null, ask = f.requested;
    return `<li class="fan${f.quality !== "ok" ? " stale" : f.ok ? "" : " bad"}"><span class="nm">${esc(f.name)}</span>
      <span class="track" role="img" aria-label="${esc(f.name)}: ${flPct(f.pct)}${min != null ? `, ${translate("confirmed minimum")} ${flPct(min)}` : ""}">
        <i style="width:${clamp(f.pct ?? 0, 0, 100)}%"></i>
        ${min != null ? `<b class="mk min" style="left:${min}%" title="${translate("Confirmed minimum")} ${flPct(min)}"></b>` : ""}
        ${ask != null && (min == null || Math.abs(ask - min) > 1) ? `<b class="mk ask" style="left:${clamp(ask, 0, 100)}%" title="${translate("Asked")} ${flPct(ask)}"></b>` : ""}</span>
      <span class="r">${f.ok ? flPct(f.pct) : translate("fault")}${f.rpm != null ? `<small>${f.rpm} RPM</small>` : ""}</span>
      <small class="st">${min != null ? `≥ ${flPct(min)} · ${translate(state[f.state])}` : f.state ? translate(state[f.state]) : f.native != null ? `${translate("native")} ${flPct(f.native)}` : ""}</small></li>`;
  }).join("") || `<li class="none">${translate("No fan readings")}</li>`);
}

// ---------------------------------------------------------------- what was asked for a while
function flActive() {
  const rows = Object.entries(fl.runtime);
  setHTML($("#f-active"), rows.map(([k, r]) => `<li><span><b>${esc(translate(r.text))}</b><small>${r.left == null ? translate("until cancelled") : `<span data-until="${r.left}">${flLeft(r.left)}</span> ${translate("left")}`}${r.by ? ` · ${esc(r.by)}` : ""}</small></span>
      <span class="f-act">${r.left == null ? "" : `<button class="inline-btn" data-extend="${k}">+30 min</button>`}<button class="inline-btn" data-cancel="${k}">${translate("Cancel")}</button></span></li>`).join("") +
    (rows.length ? `<li class="f-act back"><button class="inline-btn" data-cancel="*">${translate("Return to schedule")}</button></li>` : ""));
  $("#f-active").hidden = !rows.length;
  $("#f-full").classList.toggle("on", !!fl.runtime.full);
}
$("#f-active").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.extend) flPost("extend", { key: b.dataset.extend, minutes: 30 }, "Extended by 30 minutes");
  else flPost("cancel", { keys: b.dataset.cancel === "*" ? Object.keys(fl.runtime) : [b.dataset.cancel] }, "Back to the schedule");
});
setInterval(() => {  // countdowns run between two polls
  if (!fl || route.view !== "server" || $("#v-floor").hidden) return;
  const passed = Date.now() / 1000 - flAt;
  flAll("[data-until]").forEach(el => { const t = flLeft(Math.max(0, +el.dataset.until - passed)); if (el.textContent !== t) el.textContent = t; });
}, 1000);

const FL_TIMES = [[15, "15 min"], [30, "30 min"], [60, "1 h"], [120, "2 h"], [null, "Until cancelled"]];
function flDurations(box) {
  const key = box.dataset.dur, now = flPick[key], custom = now != null && !FL_TIMES.some(([m]) => m === now);
  setHTML(box, FL_TIMES.map(([m, label]) => `<button type="button" data-min="${m}" aria-pressed="${m === now}">${translate(label)}</button>`).join("") +
    `<label class="custom${custom ? " on" : ""}"><input type="number" min="1" max="10080" step="1" value="${custom ? now : ""}" placeholder="…" aria-label="${translate("Another duration, in minutes")}"> min</label>`);
}
$$("[data-dur]").forEach(box => {
  flDurations(box);
  box.addEventListener("click", e => {
    const b = e.target.closest("[data-min]");
    if (!b) return;
    flPick[box.dataset.dur] = b.dataset.min === "null" ? null : +b.dataset.min;
    flDurations(box); flAskPreview(box.dataset.dur);
  });
  box.addEventListener("change", e => {
    const v = +e.target.value;
    if (Number.isInteger(v) && v >= 1 && v <= 10080) { flPick[box.dataset.dur] = v; lastHTML.delete(box); flDurations(box); flAskPreview(box.dataset.dur); }
    else if (e.target.value) toast("Between 1 minute and 7 days", true);
  });
});

// each slider with its number field
let flTouched = false;
function flPair(range, number, key) {
  $(range).oninput = () => { $(number).value = $(range).value; flTouched ||= key === "target"; flAskPreview(key); };
  $(number).oninput = () => { if ($(number).checkValidity() && $(number).value) { $(range).value = $(number).value; flTouched ||= key === "target"; flAskPreview(key); } };
}
flPair("#f-tg", "#f-tg-n", "target");
flPair("#f-bo", "#f-bo-n", "boost");
$$("[data-points]").forEach(b => b.onclick = () => { $("#f-bo").value = $("#f-bo-n").value = b.dataset.points; flAskPreview("boost"); });
$("#f-scope").onchange = () => flAskPreview("boost");
$("#f-abs").onchange = () => {
  const abs = $("#f-abs").checked;
  $("#f-bo").max = $("#f-bo-n").max = abs ? 100 : 60;
  $("#f-bo-unit").textContent = abs ? "%" : "points";
  flAskPreview("boost");
};

function flTargetLimits() {
  const top = Math.min(90, fl.config.safety.cpu_emergency - 3);
  for (const s of ["#f-tg", "#f-tg-n"]) { $(s).min = Math.round(tv(40)); $(s).max = Math.round(tv(top)); }
  if (!flTouched) $("#f-tg").value = $("#f-tg-n").value = Math.round(tv(fl.runtime.target?.celsius ?? 65));
  const opts = [["all", translate("All fans")], ...Object.keys(fl.config.groups).map(g => ["group:" + g, g]), ...fl.fans.map(f => [String(f.n), f.name])];
  const sel = $("#f-scope");
  if (document.activeElement !== sel) { const v = sel.value; setHTML(sel, opts.map(([k, n]) => `<option value="${esc(k)}">${esc(n)}</option>`).join("")); if (opts.some(o => o[0] === v)) sel.value = v; }
}

const flScope = v => /^\d+$/.test(v) ? [+v] : v || "all";
function flBody(key) {
  const minutes = flPick[key];
  if (key === "target") return { key, celsius: fromT(+$("#f-tg-n").value), minutes, scope: "all" };
  if (key === "boost") return $("#f-abs").checked ? { key: "absolute", pct: +$("#f-bo-n").value, minutes, scope: flScope($("#f-scope").value) }
    : { key, points: +$("#f-bo-n").value, minutes, scope: flScope($("#f-scope").value) };
  if (key === "override") return { key, profile: $("#f-profile").value, minutes };
  return { key: "full", minutes };
}
const flPreviews = { target: "#f-tg-say", boost: "#f-bo-say", override: "#f-pr-say" };
function flSay(el, p) {
  const duty = fl.fans.map(f => f.pct).filter(v => v != null);
  el.className = "say" + (p.warnings?.length ? " warn" : "");
  el.innerHTML = `<b>${esc(translate(p.text))}</b>${p.floor != null ? ` · ${translate("now at least")} ${flPct(p.floor)}${duty.length ? `, ${translate("fans are at")} ${flPct(Math.max(...duty))}` : ""}` : ""}` +
    (p.warnings || []).map(w => `<br>${esc(localize(w))}`).join("");
}
function flAskPreview(key) {
  if (!flPreviews[key]) return;
  clearTimeout(flPreview);
  flPreview = setTimeout(async () => {
    const el = $(flPreviews[key]), r = await api(`/api/floor/preview?server=${encodeURIComponent(route.id)}`, flBody(key)).catch(() => null);
    if (!r) return;
    if (r.ok) flSay(el, await r.json()); else { el.className = "say bad"; el.textContent = await failure(r); }
  }, 250);
}
$$("[data-ask]").forEach(b => b.onclick = async () => {
  const key = b.dataset.ask;
  b.disabled = true;
  try { if (await flPost("ask", flBody(key), fl.mode === "control" ? "Applied" : "Saved. Nothing is sent to the fans in this mode")) flTouched = false; } finally { b.disabled = false; }
});

$("#f-cmd").onsubmit = async e => {
  e.preventDefault();
  const el = $("#f-cmd-say"), r = await api(`/api/floor/preview?server=${encodeURIComponent(route.id)}`, { phrase: $("#f-cmd-text").value });
  flCommand = null;
  $("#f-cmd-go").hidden = true;
  if (!r.ok) { el.className = "say bad"; el.textContent = await failure(r); return; }
  flCommand = await r.json();
  flSay(el, flCommand);
  $("#f-cmd-go").hidden = false;
  $("#f-cmd-go").focus();
};
$("#f-cmd-text").oninput = () => { flCommand = null; $("#f-cmd-go").hidden = true; };
$("#f-cmd-go").onclick = async () => {
  if (!flCommand) return;
  const c = flCommand, ok = c.action === "cancel" ? await flPost("cancel", { keys: c.keys }, "Cancelled") : await flPost("ask", { ...c.body, key: c.key }, "Applied");
  if (ok) { flCommand = null; $("#f-cmd").reset(); $("#f-cmd-go").hidden = true; $("#f-cmd-say").textContent = ""; }
};

function flProfiles() {
  const sel = $("#f-profile");
  if (document.activeElement === sel) return;
  const v = sel.value;
  setHTML(sel, Object.entries(fl.config.profiles).map(([id, p]) => `<option value="${id}">${esc(translate(p.name))}${id === fl.config.profile ? ` (${translate("default")})` : ""}</option>`).join(""));
  sel.value = fl.config.profiles[v] && sel.dataset.set ? v : fl.profile;
}
$("#f-profile").onchange = () => { $("#f-profile").dataset.set = "1"; flAskPreview("override"); };

// ---------------------------------------------------------------- mode
$("#f-mode").addEventListener("click", async e => {
  const mode = e.target.closest("[data-fmode]")?.dataset.fmode;
  if (!mode || mode === fl.mode) return;
  if (mode === "control") {
    const bad = fl.checks.filter(c => c.ok !== true);
    if (bad.length) { flShow("checks"); $("#f-tabs").scrollIntoView({ behavior: "smooth" }); return toast(`Not yet: ${bad.length} check${bad.length > 1 ? "s" : ""} left`, true); }
    if (!confirm(translate("Let the profile raise the fans' minimum speeds from now on? The server can always go faster on its own."))) return;
  } else if (fl.mode === "control" && !confirm(translate("Stop controlling? The native minimums are restored first if the server is cool; otherwise the raised ones stay."))) return;
  const v = await flPost("mode", { mode });
  if (v) toast(v.result && !v.result.restored ? `Raised minimums were left in place: ${v.result.why}` : { monitor: "Monitoring only", dry_run: "Dry run", control: "Control is on" }[mode]);
});

// ---------------------------------------------------------------- tabs
function flShow(tab) {
  flTab = tab;
  flAll("#f-tabs button").forEach(b => { b.setAttribute("aria-selected", b.dataset.tab === tab); b.tabIndex = b.dataset.tab === tab ? 0 : -1; });
  flAll("[data-tabpanel]").forEach(p => p.hidden = p.dataset.tabpanel !== tab);
  flPanels();
}
$("#f-tabs").addEventListener("click", e => { if (e.target.dataset.tab) flShow(e.target.dataset.tab); });
$("#f-tabs").addEventListener("keydown", e => {
  const all = flAll("#f-tabs button"), i = all.indexOf(e.target), to = { ArrowRight: i + 1, ArrowLeft: i - 1 }[e.key];
  if (to == null || i < 0) return;
  const b = all[(to + all.length) % all.length];
  flShow(b.dataset.tab); b.focus();
});
function flPanels() {
  if (!fl) return;
  ({ profiles: flEditor, schedule: flSchedule, safety: flSafety, sensors: flSensors, checks: flChecks, history: flLog })[flTab]();
  const sv = $("#f-save");
  sv.hidden = !flDirty || !flAdmin();
}
const flIdle = box => !(box.contains(document.activeElement) && ["INPUT", "SELECT"].includes(document.activeElement.tagName));
function flTouch(redraw = true) { flDirty = true; $("#f-save").hidden = false; $("#f-save-say").textContent = ""; if (redraw) flPanels(); flCheckDraft(); }
let flChecking;
function flCheckDraft() {  // what the edited settings would ask for now, or what is wrong with them
  clearTimeout(flChecking);
  flChecking = setTimeout(async () => {
    const r = await api(`/api/floor/preview?server=${encodeURIComponent(route.id)}`, { config: flDraft, key: "override", profile: flProfile, minutes: null }).catch(() => null);
    if (!r || !flDirty) return;
    const el = $("#f-save-say");
    if (r.ok) { const p = await r.json(); el.className = "state"; el.textContent = `${flDraft.profiles[flProfile].name}: ${translate("now at least")} ${flPct(p.floor)}`; }
    else { el.className = "state dirty"; el.textContent = await failure(r); }
    $("#f-apply").disabled = !r.ok;
  }, 300);
}
$("#f-apply").onclick = async () => {
  $("#f-apply").disabled = true;
  const cfg = structuredClone(flDraft);
  delete cfg.mode;
  flDirty = false;
  if (!await flPost("config", cfg, "Settings saved")) { flDirty = true; flDraft = { ...cfg, mode: fl.config.mode }; }
  $("#f-apply").disabled = false;
  $("#f-save").hidden = !flDirty;
};
$("#f-discard").onclick = () => { flDirty = false; flDraft = structuredClone(fl.config); if (!flDraft.profiles[flProfile]) flProfile = flDraft.profile; $("#f-save").hidden = true; flPanels(); };

// ---------------------------------------------------------------- profiles and curves
const FLW = 520, FLH = 250, FLP = { l: 38, r: 12, t: 14, b: 28 };
const flX = t => FLP.l + (t - 15) / 85 * (FLW - FLP.l - FLP.r), flY = v => FLP.t + (1 - v / 100) * (FLH - FLP.t - FLP.b);
const flT = x => 15 + (x - FLP.l) / (FLW - FLP.l - FLP.r) * 85, flV = y => 100 * (1 - (y - FLP.t) / (FLH - FLP.t - FLP.b));
const flSources = () => [["cpu", "Hottest CPU package"], ["inlet", "Inlet air"], ["storage", "Hottest drive"], ...fl.readings.filter(r => r.kind !== "cpu_core").map(r => [r.key, `${r.name} (${r.source})`])];
function flSourceNow(src) {
  const ok = fl.readings.filter(r => r.quality === "ok");
  const rows = src === "cpu" ? ok.filter(r => r.kind === "cpu_package") : src === "storage" ? ok.filter(r => r.kind === "storage") : src === "inlet" ? ok.filter(r => r.kind === "inlet") : ok.filter(r => r.key === src);
  return rows.length ? Math.max(...rows.map(r => r.value)) : null;
}
const flScopes = v => { const cur = Array.isArray(v) ? v.join(", ") : null; return [["all", translate("All fans")], ...Object.keys(flDraft.groups).map(g => ["group:" + g, g]), ...fl.fans.map(f => [String(f.n), f.name]), ...(cur && !fl.fans.some(f => String(f.n) === cur) ? [[cur, `${translate("Fans")} ${cur}`]] : [])]; };
const flOptions = (rows, v) => rows.map(([k, n]) => `<option value="${esc(k)}"${k === v ? " selected" : ""}>${esc(translate(n))}</option>`).join("");
const flScopeKey = v => Array.isArray(v) ? v.join(", ") : v;
const flScopeOf = k => /^[\d, ]+$/.test(k) ? k.split(",").map(Number) : k;

function flEditor() {
  const box = $("#f-pedit"), p = flDraft.profiles[flProfile] || flDraft.profiles[flProfile = flDraft.profile];
  if (flCurve >= p.curves.length) flCurve = 0;
  if (flIdle($("#f-plist"))) setHTML($("#f-plist"), Object.entries(flDraft.profiles).map(([id, q]) => `<button type="button" data-prof="${id}" aria-pressed="${id === flProfile}">${esc(translate(q.name))}${id === fl.profile ? ` <i>${translate("in use")}</i>` : ""}</button>`).join(""));
  if (flIdle(box)) {
    const c = p.curves[flCurve];
    setHTML(box, `<div class="f-row"><label>${translate("Name")}<input data-p="name" value="${esc(p.name)}" maxlength="40"></label>
        <label>${translate("Never ask less than")}<span class="num"><input type="number" data-p="min_floor" min="0" max="100" value="${p.min_floor}"><span class="muted">%</span></span></label>
        <label>${translate("Never ask more than")}<span class="num"><input type="number" data-p="max_floor" min="10" max="100" value="${p.max_floor ?? 100}"><span class="muted">%</span></span></label>
        <label>${translate("Keep CPU under")}<span class="num"><input type="number" data-p="target" value="${p.target == null ? "" : Math.round(tv(p.target))}" placeholder="—"><span class="muted">${tu()}</span></span></label></div>
      <p class="help">${esc(translate(p.note || ""))}</p>
      <div class="f-curves" role="group" aria-label="${translate("Curves")}">${p.curves.map((q, i) => `<button type="button" data-curve-i="${i}" aria-pressed="${i === flCurve}">${esc(translate(q.name))}</button>`).join("")}<button type="button" data-curve-add>+ ${translate("Curve")}</button></div>
      ${c ? `<div class="f-row"><label>${translate("Follows")}<select data-c="source">${flOptions(flSources().some(s => s[0] === c.source) ? flSources() : [...flSources(), [c.source, c.source]], c.source)}</select></label>
        <label>${translate("Moves")}<select data-c="scope">${flOptions(flScopes(c.scope), flScopeKey(c.scope))}</select></label>
        <button type="button" class="inline-btn f-act" data-curve-del>${translate("Remove curve")}</button></div>` : ""}`);
  }
  flDrawCurve();
  const pts = $("#f-points"), c = p.curves[flCurve];
  if (flIdle(pts)) setHTML(pts, !c ? "" : c.points.map((q, i) => `<div class="cp" data-i="${i}"><span class="num"><input type="number" data-k="0" value="${Math.round(tv(q[0]))}" aria-label="${translate("Point")} ${i + 1}: ${translate("temperature")}"><span class="muted">${tu()}</span></span>
      <span class="arrow" aria-hidden="true">→</span><span class="num"><input type="number" data-k="1" min="0" max="100" value="${q[1]}" aria-label="${translate("Point")} ${i + 1}: ${translate("minimum")}"><span class="muted">%</span></span>
      <button type="button" class="inline-btn" data-del ${c.points.length <= 2 ? "disabled" : ""} aria-label="${translate("Remove point")} ${i + 1}">×</button></div>`).join("") + `<button type="button" class="inline-btn" data-add>${translate("Add a point")}</button>`);
  $("#f-pdefault").disabled = flDraft.profile === flProfile;
  $("#f-pdelete").disabled = flDraft.profile === flProfile || Object.keys(flDraft.profiles).length < 2;
}
const flPoints = () => flDraft.profiles[flProfile].curves[flCurve]?.points;

function flDrawCurve() {
  const c = flDraft.profiles[flProfile].curves[flCurve], svg = $("#f-curve");
  svg.closest(".curve-box").hidden = !c;
  if (!c) return;
  const pts = c.points, limit = flDraft.safety.cpu_emergency;
  let g = "";
  for (let v = 0; v <= 100; v += 25) g += `<line class="g" x1="${FLP.l}" x2="${FLW - FLP.r}" y1="${flY(v)}" y2="${flY(v)}"/><text x="${FLP.l - 6}" y="${flY(v) + 3.5}" text-anchor="end">${v}%</text>`;
  for (let t = 20; t <= 100; t += 10) g += `<text x="${flX(t)}" y="${FLH - 9}" text-anchor="middle">${fmt(tv(t))}°</text>`;
  if (c.source === "cpu") g += `<line class="fs" x1="${flX(limit)}" x2="${flX(limit)}" y1="${FLP.t}" y2="${FLH - FLP.b}"/><text class="fs-text" x="${flX(limit) - 4}" y="${FLH - FLP.b - 8}" text-anchor="end">${translate("Emergency")} ${fmt(tv(limit))}°</text>`;
  const line = [[15, pts[0][1]], ...pts, [100, pts.at(-1)[1]]].map(([t, v]) => `${flX(clamp(t, 15, 100)).toFixed(1)},${flY(v).toFixed(1)}`).join(" ");
  const prof = flDraft.profiles[flProfile], least = prof.min_floor, most = prof.max_floor ?? 100;
  if (least > 0) g += `<rect class="cap" x="${FLP.l}" y="${flY(least)}" width="${FLW - FLP.l - FLP.r}" height="${flY(0) - flY(least)}"/>`;
  if (most < 100) g += `<rect class="cap" x="${FLP.l}" y="${flY(100)}" width="${FLW - FLP.l - FLP.r}" height="${flY(most) - flY(100)}"/>`;
  g += `<polygon class="area" points="${flX(15)},${flY(0)} ${line} ${flX(100)},${flY(0)}"/><polyline class="line" points="${line}"/>`;
  const now = flSourceNow(c.source);
  if (now != null) {
    const v = flAtCurve(pts, now), left = now > 75;
    g += `<line class="now-l" x1="${flX(now)}" x2="${flX(now)}" y1="${flY(v)}" y2="${FLH - FLP.b}"/><circle class="now" cx="${flX(now)}" cy="${flY(v)}" r="4"/>
      <text x="${flX(now) + (left ? -8 : 8)}" y="${flY(v) + 16}" text-anchor="${left ? "end" : "start"}" style="fill:var(--accent)">${fmt(tv(now))}° → ${fmt(v)}%</text>`;
  }
  pts.forEach((p, i) => g += `<g class="pt" data-i="${i}" tabindex="0" role="slider" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p[1]}" aria-valuetext="${fmt(tv(p[0]))} ${tu()}, ${p[1]} %" aria-label="${translate("Curve point")} ${i + 1}">
      <circle cx="${flX(p[0])}" cy="${flY(p[1])}" r="15" fill="transparent"/><circle cx="${flX(p[0])}" cy="${flY(p[1])}" r="5"/></g>`);
  const at = document.activeElement?.closest?.("#f-curve .pt")?.dataset.i;
  if (lastHTML.get(svg) === g) return;
  lastHTML.set(svg, g);
  svg.innerHTML = g;
  if (at != null) $(`#f-curve .pt[data-i="${at}"]`)?.focus();
}
function flAtCurve(p, t) {
  if (t <= p[0][0]) return p[0][1];
  for (let i = 1; i < p.length; i++) if (t <= p[i][0]) return p[i - 1][1] + (p[i][1] - p[i - 1][1]) * (t - p[i - 1][0]) / (p[i][0] - p[i - 1][0]);
  return p.at(-1)[1];
}
// a point stays between its neighbours: temperatures rise and floors never fall from left to right
function flMove(i, t, v) {
  const p = flPoints(), lo = p[i - 1], hi = p[i + 1];
  p[i] = [clamp(Math.round(t), lo ? lo[0] + 1 : 0, hi ? hi[0] - 1 : 110), clamp(Math.round(v), lo ? lo[1] : 0, hi ? hi[1] : 100)];
}
const flSvg = $("#f-curve");
const flAt2 = e => { const r = flSvg.getBoundingClientRect(); return [flT((e.clientX - r.left) / r.width * FLW), flV((e.clientY - r.top) / r.height * FLH), r]; };
flSvg.addEventListener("pointerdown", e => { const g = e.target.closest(".pt"); if (!g || !flAdmin()) return; flDrag = +g.dataset.i; flSvg.setPointerCapture(e.pointerId); });
flSvg.addEventListener("pointermove", e => {
  if (flDrag == null) return;
  const [t, v, r] = flAt2(e), tip = $("#f-tip");
  flMove(flDrag, t, v);
  const p = flPoints()[flDrag];
  tip.style.display = "block"; tip.style.left = flX(p[0]) / FLW * r.width + "px"; tip.style.top = flY(p[1]) / FLH * r.height + "px";
  tip.textContent = `${fmt(tv(p[0]))} ${tu()} → ${p[1]} %`;
  flDirty = true;
  flDrawCurve();
});
for (const ev of ["pointerup", "pointercancel"]) flSvg.addEventListener(ev, () => { if (flDrag == null) return; flDrag = null; $("#f-tip").style.display = "none"; flTouch(); });
flSvg.addEventListener("keydown", e => {
  const g = e.target.closest(".pt"), step = e.shiftKey ? 5 : 1;
  if (!g || !flAdmin()) return;
  const i = +g.dataset.i, [t, v] = flPoints()[i], to = { ArrowUp: [t, v + step], ArrowDown: [t, v - step], ArrowRight: [t + step, v], ArrowLeft: [t - step, v] }[e.key];
  if (to) { e.preventDefault(); flMove(i, ...to); flTouch(); }
  else if ((e.key === "Delete" || e.key === "Backspace") && flPoints().length > 2) { e.preventDefault(); flPoints().splice(i, 1); flTouch(); }
});
function flAddPoint(t) {
  const p = flPoints();
  if (p.length >= 20) return toast("20 points at most", true);
  if (t == null) {  // halfway along the widest gap
    let best = [p.at(-1)[0], p.at(-1)[0] + 10];
    for (let i = 1; i < p.length; i++) if (p[i][0] - p[i - 1][0] > best[1] - best[0]) best = [p[i - 1][0], p[i][0]];
    t = (best[0] + best[1]) / 2;
  }
  t = Math.round(t);
  if (p.some(q => q[0] === t)) return;
  p.push([t, Math.round(flAtCurve(p, t))]);
  p.sort((a, b) => a[0] - b[0]);
  flTouch();
}
flSvg.addEventListener("dblclick", e => { if (!flAdmin()) return; const g = e.target.closest(".pt"); if (!g) return flAddPoint(flAt2(e)[0]); if (flPoints().length > 2) { flPoints().splice(+g.dataset.i, 1); flTouch(); } });
$("#f-points").addEventListener("change", e => {
  const row = e.target.closest(".cp"), v = +e.target.value;
  if (!row || e.target.value === "" || !Number.isFinite(v)) return;
  const i = +row.dataset.i, p = flPoints();
  if (e.target.dataset.k === "0") p[i][0] = Math.round(fromT(v)); else p[i][1] = v;  // the server says what is wrong with it, if anything
  p.sort((a, b) => a[0] - b[0]);
  flTouch(false); flDrawCurve();
});
$("#f-points").addEventListener("click", e => {
  if (e.target.dataset.add != null) return flAddPoint();
  const d = e.target.closest("[data-del]");
  if (d) { flPoints().splice(+d.closest(".cp").dataset.i, 1); flTouch(); }
});
$("#f-plist").addEventListener("click", e => { const b = e.target.closest("[data-prof]"); if (b) { flProfile = b.dataset.prof; flCurve = 0; flPanels(); if (flDirty) flCheckDraft(); } });
$("#f-pedit").addEventListener("change", e => {
  const p = flDraft.profiles[flProfile], el = e.target;
  if (el.dataset.p === "name") p.name = el.value.trim() || p.name;
  if (el.dataset.p === "min_floor") { p.min_floor = +el.value; if ((p.max_floor ?? 100) < p.min_floor) p.max_floor = p.min_floor; }
  if (el.dataset.p === "max_floor") { p.max_floor = +el.value; if (p.min_floor > p.max_floor) p.min_floor = p.max_floor; }
  if (el.dataset.p === "target") p.target = el.value === "" ? null : fromT(+el.value);
  if (el.dataset.c === "source") { const c = p.curves[flCurve]; c.source = el.value; c.name = el.selectedOptions[0].textContent.slice(0, 60); }
  if (el.dataset.c === "scope") p.curves[flCurve].scope = flScopeOf(el.value);
  flTouch(false); flDrawCurve();
});
$("#f-pedit").addEventListener("click", e => {
  const p = flDraft.profiles[flProfile], b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.curveI != null) { flCurve = +b.dataset.curveI; return flPanels(); }
  if (b.dataset.curveAdd != null) { p.curves.push({ name: "Hottest drive", source: "storage", scope: "all", points: [[40, 25], [50, 40], [60, 100]] }); flCurve = p.curves.length - 1; flTouch(); }
  if (b.dataset.curveDel != null) { p.curves.splice(flCurve, 1); flCurve = 0; flTouch(); }
});
const flNewId = name => { const base = name.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 34) || "profile"; let id = base, n = 2; while (flDraft.profiles[id]) id = `${base}-${n++}`; return id; };
$("#f-pclone").onclick = () => {
  const p = structuredClone(flDraft.profiles[flProfile]);
  p.name = `${p.name} 2`.slice(0, 40);
  const id = flNewId(p.name);
  flDraft.profiles[id] = p; flProfile = id; flTouch();
};
$("#f-curves").onclick = () => { flProfile = fl.profile || flProfile; flCurve = 0; flShow("profiles"); $("#f-tabs").scrollIntoView({ behavior: "smooth" }); };
$("#f-pdefault").onclick = () => { flDraft.profile = flProfile; flTouch(); };
$("#f-pdelete").onclick = () => {
  if (flDraft.schedule.entries.some(e => e.profile === flProfile)) return toast("The schedule uses this profile", true);
  delete flDraft.profiles[flProfile]; flProfile = flDraft.profile; flTouch();
};
$("#f-pexport").onclick = () => {
  const url = URL.createObjectURL(new Blob([JSON.stringify({ format: "fan-control-profile", profile: flDraft.profiles[flProfile] }, null, 2)], { type: "application/json" }));
  const a = Object.assign(document.createElement("a"), { href: url, download: `${flProfile}.fan-profile.json` });
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$("#f-pimport").onchange = async e => {
  try {
    const d = JSON.parse(await e.target.files[0].text());
    if (d.format !== "fan-control-profile" || !d.profile?.name || !Array.isArray(d.profile.curves)) throw new Error();
    const id = flNewId(d.profile.name);
    flDraft.profiles[id] = d.profile; flProfile = id; flCurve = 0; flTouch();
  } catch { toast("That file is not a fan profile", true); }
  e.target.value = "";
};

// ---------------------------------------------------------------- schedule
function flSchedule() {
  const s = flDraft.schedule, box = $("#f-sched");
  flAll("#f-sched-on button").forEach(b => b.setAttribute("aria-pressed", b.dataset.on === String(s.enabled)));
  if (document.activeElement !== $("#f-tz")) $("#f-tz").value = s.timezone;
  $("#f-next").textContent = !fl.config.schedule.enabled ? "The schedule is off: the default profile runs." : fl.next ? `Now ${fl.config.profiles[fl.profile]?.name}. ${fl.config.profiles[fl.next.profile]?.name} ${flWhen(fl.next.t)}.` : "No change in the next 8 days.";
  if (!flIdle(box)) return;
  const profs = Object.entries(flDraft.profiles).map(([k, p]) => [k, p.name]);
  setHTML(box, s.entries.map((p, i) => `<div class="prof" data-i="${i}">
      <span class="days">${DAY_NAMES.map((d, n) => `<button type="button" data-day="${n}" aria-pressed="${p.days.includes(n)}" aria-label="${translate(d)}" title="${translate(d)}">${translate(d)[0]}</button>`).join("")}</span>
      <input type="time" data-k="start" value="${p.start}" aria-label="${translate("Start")}"> – <input type="time" data-k="end" value="${p.end}" aria-label="${translate("End")}">
      <select data-k="profile" aria-label="${translate("Profile")}">${flOptions(profs, p.profile)}</select>
      <button type="button" class="inline-btn" data-up ${i ? "" : "disabled"} aria-label="${translate("Move up")}">↑</button><button type="button" class="inline-btn" data-del aria-label="${translate("Remove")}">×</button></div>`).join("") +
    `<button type="button" class="inline-btn" data-add>${translate("Add a time")}</button>`);
}
$("#f-sched-on").addEventListener("click", e => { if (e.target.dataset.on) { flDraft.schedule.enabled = e.target.dataset.on === "true"; flTouch(); } });
$("#f-tz").onchange = e => { flDraft.schedule.timezone = e.target.value.trim(); flTouch(false); };
$("#f-sched").addEventListener("click", e => {
  const list = flDraft.schedule.entries, row = e.target.closest(".prof"), i = row && +row.dataset.i, d = e.target.dataset;
  if (d.add != null) list.push({ name: "", days: [0, 1, 2, 3, 4, 5, 6], start: "22:00", end: "07:00", profile: flDraft.profiles.night ? "night" : flDraft.profile, enabled: true });
  else if (d.day != null) { const n = +d.day, days = list[i].days; list[i].days = days.includes(n) ? days.filter(x => x !== n) : [...days, n].sort(); }
  else if (d.up != null) [list[i - 1], list[i]] = [list[i], list[i - 1]];
  else if (d.del != null) list.splice(i, 1);
  else return;
  flTouch();
});
$("#f-sched").addEventListener("change", e => { const row = e.target.closest(".prof"), k = e.target.dataset.k; if (!row || !k || !e.target.value) return; const p = flDraft.schedule.entries[+row.dataset.i]; p[k] = e.target.value; if (k === "profile") p.name = ""; flTouch(false); });

// ---------------------------------------------------------------- protection, smoothing, groups
const FL_FIELDS = [
  ["safety", "cpu_emergency", "Emergency at", "All fans to 100% when a CPU package gets this hot, whatever else is set", "t"],
  ["safety", "failure_floor", "Lost sensor or failed fan", "The minimum while a needed reading is missing or a fan has failed", "%"],
  ["safety", "component_margin", "Room below a part's own limit", "Drives, memory and cards ask for more cooling this close to their limit", "d"],
  ["safety", "inlet_alert", "Inlet air alert", "Fans do not fix a room that is too hot; this tells you", "t"],
  ["smoothing", "hysteresis", "Slow down only when cooler by", "Keeps the fans from going up and down around one temperature", "d"],
  ["smoothing", "hold", "Wait before slowing down", "Speeding up never waits", "s"],
  ["smoothing", "down_rate", "Slow down by at most", "Points a minute", "%"],
  ["smoothing", "average", "Average the CPU over", "Each short task makes it jump; near the emergency limit it counts as read", "s"],
];
function flSafety() {
  const box = $("#f-safety");
  const u = { t: tu(), d: tu(), "%": "%", s: "s" };
  if (flIdle(box)) setHTML(box, FL_FIELDS.map(([a, k, label, help, kind]) => `<div class="f"><label for="f-${k}">${translate(label)}<small>${translate(help)}</small></label>
      <div class="num"><input type="number" id="f-${k}" data-a="${a}" data-k="${k}" data-kind="${kind}" value="${+Number(kind === "t" ? tv(flDraft[a][k]) : kind === "d" ? td(flDraft[a][k]) : flDraft[a][k]).toFixed(1)}"><span class="muted">${u[kind]}</span></div></div>`).join("") +
    (fl.kind === "ilo" ? `<div class="f"><label for="f-transport">${translate("Connection to the iLO")}<small>${translate("Automatic uses a direct way if this server has one, else the network")}</small></label><select id="f-transport">${flOptions([["auto", "Automatic"], ["direct", "Direct only"], ["lan", "Network only"]], flDraft.transport)}</select></div>` : ""));
  const gb = $("#f-groups");
  if (flIdle(gb)) setHTML(gb, Object.entries(flDraft.groups).map(([name, fans]) => `<div class="grp" data-g="${esc(name)}"><b>${esc(name)}</b><span class="days">${fl.fans.map(f => `<button type="button" data-fan="${f.n}" aria-pressed="${fans.includes(f.n)}" aria-label="${esc(name)}: ${esc(f.name)}">${f.n}</button>`).join("")}</span><button type="button" class="inline-btn" data-del aria-label="${translate("Remove")} ${esc(name)}">×</button></div>`).join("") || `<p class="hint">${translate("No groups: every curve moves all fans.")}</p>`);
}
$("#f-safety").addEventListener("change", e => {
  const { a, k, kind } = e.target.dataset, v = +e.target.value;
  if (e.target.id === "f-transport") flDraft.transport = e.target.value;
  else if (a && e.target.value !== "") flDraft[a][k] = kind === "t" ? fromT(v) : kind === "d" && isF() ? Math.round(v * 50 / 9) / 10 : v;
  flTouch(false);
});
$("#f-gnew").onsubmit = e => {
  e.preventDefault();
  const name = $("#f-gname").value.trim();
  if (!name || flDraft.groups[name]) return;
  flDraft.groups[name] = fl.fans.slice(0, 1).map(f => f.n);
  e.target.reset(); flTouch();
};
$("#f-groups").addEventListener("click", e => {
  const g = e.target.closest(".grp")?.dataset.g, n = +e.target.dataset.fan;
  if (!g) return;
  if (e.target.dataset.del != null) {
    if (Object.values(flDraft.profiles).some(p => p.curves.some(c => c.scope === "group:" + g))) return toast("A curve uses this group", true);
    delete flDraft.groups[g];
  } else if (n) {
    const f = flDraft.groups[g], next = f.includes(n) ? f.filter(x => x !== n) : [...f, n].sort((a, b) => a - b);
    if (!next.length) return toast("A group needs at least one fan", true);
    flDraft.groups[g] = next;
  } else return;
  flTouch();
});

// ---------------------------------------------------------------- sensors
const FL_KINDS = [["cpu_package", "CPU packages"], ["inlet", "Inlet air"], ["storage", "Storage"], ["memory", "Memory"], ["cpu_bmc", "CPU as the BMC sees it"], ["expansion", "Cards and network"], ["power", "Power"], ["chassis", "Chassis"], ["board", "Motherboard"], ["pushed", "Pushed"], ["cpu_core", "CPU cores"]];
function flSensors() {
  const box = $("#f-sensors");
  if (!flIdle(box)) return;
  const known = new Set(FL_KINDS.map(k => k[0])), rows = k => fl.readings.filter(r => r.kind === k);
  const kinds = [...FL_KINDS, ...[...new Set(fl.readings.map(r => r.kind))].filter(k => !known.has(k)).map(k => [k, cap(k)])];
  const open = new Set(flAll("#f-sensors details[open]").map(d => d.dataset.kind));
  setHTML(box, kinds.filter(([k]) => rows(k).length).map(([k, label]) => `<details data-kind="${k}"${open.has(k) || (!open.size && ["cpu_package", "inlet", "storage"].includes(k)) ? " open" : ""}><summary>${translate(label)} <small>${rows(k).length}</small></summary>
    <div class="scroll"><table><thead><tr><th>${translate("Sensor")}</th><th class="r">${translate("Now")}</th><th class="r">${translate("Limit")}</th><th class="r">${translate("Alert at")}</th><th>${translate("Source")}</th></tr></thead><tbody>
    ${rows(k).map(r => `<tr class="${r.quality === "ok" ? "" : "stale"}"><td>${esc(r.name)}</td><td class="r">${r.value == null ? "—" : flDeg(r.value, 0)}</td><td class="r">${flDeg(r.crit)}</td>
      <td class="r"><input type="number" data-limit="${esc(r.key)}" value="${flDraft.limits[r.key] == null ? "" : Math.round(tv(flDraft.limits[r.key]))}" placeholder="—" aria-label="${esc(r.name)}: ${translate("Alert at")}"></td>
      <td class="muted">${translate(r.source)}${r.quality === "ok" ? "" : ` · ${translate(r.quality)}`}${r.needs_lan ? ` · ${translate("network")}` : ""}</td></tr>`).join("")}</tbody></table></div></details>`).join(""));
}
$("#f-sensors").addEventListener("change", e => { const k = e.target.dataset.limit; if (!k) return; if (e.target.value === "") delete flDraft.limits[k]; else flDraft.limits[k] = fromT(+e.target.value); flTouch(false); });
$("#f-sensors").addEventListener("toggle", e => { if (e.target.tagName === "DETAILS") lastHTML.delete($("#f-sensors")); }, true);

// ---------------------------------------------------------------- checks and commissioning
function flChecks() {
  const box = $("#f-checks"), it = fl.ilo || {}, t = fl.test, shown = fl.pins?.shown || {}, taken = fl.pins?.accepted || {};
  setHTML($("#f-checklist"), fl.checks.map(c => `<li class="${c.ok === true ? "ok" : c.ok === false ? "bad" : ""}"><span class="ck" aria-hidden="true">${c.ok === true ? "✓" : c.ok === false ? "✕" : "?"}</span><span><b>${translate(c.label)}</b><span class="sr">: ${translate(c.ok === true ? "passed" : c.ok === false ? "failed" : "not known")}</span><small>${esc(localize(c.detail))}</small></span></li>`).join(""));
  const steps = [], rest = fl.checks.filter(c => c.ok !== true && c.id !== "test");
  if (fl.pins && !(taken.ssh && taken.tls)) steps.push(`<h3>${translate("Is this your iLO?")}</h3><p>${translate("Compare these with what the iLO shows on its own pages (Administration, Security). Nothing is sent to it before.")}</p>
      <dl class="pins"><dt>SSH</dt><dd class="mono">${esc(shown.ssh || "—")}</dd><dt>TLS</dt><dd class="mono">${esc(shown.tls || "—")}</dd></dl>
      <button class="btn" data-do="look">${translate("Read them")}</button> ${shown.ssh && shown.tls ? `<button class="btn primary" data-do="pins">${translate("They match")}</button>` : ""}`);
  const base = fl.checks.find(c => c.id === "baseline"), caps = fl.checks.find(c => c.id === "caps");
  if (fl.kind === "ilo" && taken.ssh && (base?.ok !== true || caps?.ok !== true)) {
    const lows = Object.values(it.duty_low || {}), mins = it.duty_since ? (fl.now - it.duty_since) / 60 : 0, seen = fl.registers.visible;
    steps.push(`<h3>${translate("Native minimums")}</h3><p>${translate(seen ? "The registers were read, but someone signed in to the iLO since it started, so an admin has to say these are the firmware's own."
      : "This iLO shows its fan registers only to the first session after it starts. Either accept the lowest speeds observed as the minimums, which can only be higher than the real ones, or restart the iLO to read them.")}</p>
      ${lows.length ? `<p class="mono">${translate("Lowest seen")}: ${lows.map(v => fmt(v / 2.55, 1) + "%").join(" ")} (${fmt(mins)} min)</p>` : ""}
      <button class="btn" data-do="baseline">${translate("Accept these minimums")}</button> <button class="btn" data-do="reset">${translate("Restart the iLO…")}</button>`);
  }
  if (!rest.length) steps.push(`<h3>${translate("Test")}</h3><p>${translate("Each fan in turn runs a few points faster and back, to prove the command reaches it. About a minute per fan.")}</p>
      <button class="btn${it.commissioned?.ok ? "" : " primary"}" data-do="test" ${t?.running || fl.mode === "control" ? "disabled" : ""}>${translate(t?.running ? "Testing…" : it.commissioned?.ok ? "Test again" : "Start the test")}</button>`);
  setHTML($("#f-steps"), steps.map(s => `<div class="step f-act">${s}</div>`).join(""));
  const rows = (t?.rows?.length ? t.rows : it.commissioned?.rows) || [];
  setHTML($("#f-testrows"), !rows.length ? "" : `<div class="scroll"><table><thead><tr><th>${translate("Fan")}</th><th class="r">${translate("Before")}</th><th class="r">${translate("Asked")}</th><th class="r">${translate("After")}</th><th class="r">${translate("Back")}</th><th></th></tr></thead><tbody>${rows.map(r => `<tr><td>${translate("Fan")} ${r.fan}</td>${["before", "asked", "after", "back"].map(k => `<td class="r">${r[k] == null ? "—" : fmt(r[k] / 2.55, 1) + "%"}</td>`).join("")}<td class="r">${r.ok ? "✓" : "✕"}</td></tr>`).join("")}</tbody></table></div>`);
  const regs = Object.entries(fl.registers?.rows || {});
  setHTML($("#f-regs"), !regs.length ? `<p class="hint">${translate(fl.links.verify.how)}</p>` : `<div class="scroll"><table><thead><tr><th>PWM</th><th class="r">${translate("Now")}</th><th class="r">min</th><th class="r">max</th><th class="r">lock</th></tr></thead><tbody>${regs.map(([i, r]) => `<tr><td>${i}</td><td class="r">${r.now ?? r.pwm ?? "—"}</td><td class="r">${r.min ?? "—"}</td><td class="r">${r.max ?? "—"}</td><td class="r">${r.lock ?? "—"}</td></tr>`).join("")}</tbody></table></div>`);
  box.classList.toggle("ready", fl.ready);
}
$("#f-steps").addEventListener("click", async e => {
  const what = e.target.dataset.do, shown = fl.pins?.shown || {};
  if (!what) return;
  e.target.disabled = true;
  try {
    if (what === "look") await flPost("pins", {});
    if (what === "pins") await flPost("pins", { accept: true, ssh: shown.ssh, tls: shown.tls }, "Accepted");
    if (what === "baseline" && confirm(translate("Accept these as the native minimums? Nothing here will ever set a fan's minimum below them."))) await flPost("accept-baseline", {}, "Accepted");
    if (what === "test") await flPost("test", { points: 4 }, "Test started");
    if (what === "reset") {
      const said = prompt(translate("The server keeps running; its iLO is gone for a minute or two, with remote console and virtual media. Type RESET ILO to go on."));
      if (said) await flPost("reset-ilo", { confirm: said }, "The iLO is restarting");
    }
  } finally { e.target.disabled = false; }
});

// ---------------------------------------------------------------- events and earlier settings
function flLog() {
  setHTML($("#f-log"), server.events.map(e => `<tr><td>${flWhen(e.t)}</td><td class="${e.level}">${esc(localize(e.msg))}</td></tr>`).join("") || `<tr class="empty"><td>${translate("Nothing yet")}</td></tr>`);
  setHTML($("#f-changes"), fl.changes.map(c => `<tr><td>${flWhen(c.t)}</td><td>${esc(translate(c.note))}<br><small class="muted">${esc(c.who)}</small></td><td class="r"><button class="inline-btn f-act" data-undo="${c.t}">${translate("Undo")}</button></td></tr>`).join("") || `<tr class="empty"><td>${translate("Nothing saved yet.")}</td></tr>`);
}
$("#f-changes").addEventListener("click", e => { const t = +e.target.dataset.undo; if (t && confirm(translate("Go back to the settings from before this change? The mode stays as it is."))) flPost("undo", { t }, "Earlier settings restored"); });

// ---------------------------------------------------------------- chart
let flLong = { key: "", at: 0, pts: [] }, flGeo = null, flHover = null;
$("#f-ranges").addEventListener("click", e => {
  if (!e.target.dataset.range) return;
  flRange = +e.target.dataset.range;
  flAll("#f-ranges button").forEach(b => b.setAttribute("aria-pressed", b === e.target));
  flChart();
});
async function flLoadLong() {
  const key = server.id + ":" + flRange;
  if (flLong.key === key && Date.now() - flLong.at < 300000) return;
  const r = await api(`/api/history?server=${encodeURIComponent(server.id)}&seconds=${flRange}`);
  if (r.ok) { flLong = { key, at: Date.now(), pts: (await r.json()).points }; flChart(); }
}
const flTwo = () => fl.cpus.length > 1;
const FL_LINES = [
  ["p0", "t", "CPU 1", "var(--cool)", ""], ["p1", "t", "CPU 2", "var(--cool)", "5 3"], ["inlet", "t", "Inlet", "var(--ink-3)", "2 3"], ["target", "t", "Target", "var(--ok)", "7 4"],
  ["fanpct", "s", "Fans now", "var(--accent)", ""], ["req", "s", "Asked minimum", "var(--accent)", "3 3"],
];
function flChart() {
  const long = flRange > 10800, svg = $("#f-chart"), W = svg.clientWidth || 800, H = svg.clientHeight || 300, l = 36, r = 42, t = 14, b = 26;
  if (long) flLoadLong().catch(() => {});
  const end = Date.now() / 1000, start = end - flRange, step = long ? 450 : (server.interval || 15) * 1.6;
  const pts = (long ? (flLong.key === server.id + ":" + flRange ? flLong.pts : []) : server.history).filter(p => p.t >= start);
  const lines = FL_LINES.filter(([k]) => pts.some(p => p[k] != null));
  const x = v => l + (v - start) / flRange * (W - l - r), yT = v => t + (1 - (clamp(v, 15, 95) - 15) / 80) * (H - t - b), yS = v => t + (1 - v / 100) * (H - t - b);
  $("#f-csv").href = `/api/history.csv?server=${encodeURIComponent(server.id)}&seconds=${flRange}`;
  setHTML($("#f-legend"), lines.map(([, , n, c, d]) => `<span><svg width="20" height="8" aria-hidden="true"><line x1="0" x2="20" y1="4" y2="4" stroke="${c}" stroke-width="2" stroke-dasharray="${d}"/></svg>${translate(!flTwo() && n === "CPU 1" ? "CPU" : n)}</span>`).join(""));
  let g = "";
  for (let v = 0; v <= 100; v += 25) g += `<line class="grid-l" x1="${l}" x2="${W - r}" y1="${yS(v)}" y2="${yS(v)}"/><text x="${W - r + 6}" y="${yS(v) + 4}">${v}%</text><text x="${l - 6}" y="${yS(v) + 4}" text-anchor="end">${fmt(tv(15 + v * .8))}°</text>`;
  const n = W < 520 ? 3 : 6;
  for (let i = 0; i <= n; i++) { const at = start + flRange * i / n; g += `<text x="${x(at)}" y="${H - 6}" text-anchor="${i === 0 ? "start" : i === n ? "end" : "middle"}">${flRange > 86400 ? new Date(at * 1000).toLocaleDateString([], { weekday: "short", day: "numeric" }) : time(at)}</text>`; }
  let bad = null;
  const close = at => { if (bad != null) g += `<rect class="alarm" x="${x(bad)}" y="${t}" width="${Math.max(2, x(at) - x(bad))}" height="${H - t - b}"/>`; bad = null; };
  let prof = null;
  pts.forEach((p, i) => {
    if (p.alarm) bad ??= p.t; else close(p.t);
    if (p.prof && prof && p.prof !== prof) g += `<line class="prof-l" x1="${x(p.t)}" x2="${x(p.t)}" y1="${t}" y2="${H - b}"/><text x="${x(p.t) + 4}" y="${t + 9}">${esc(fl.config.profiles[p.prof]?.name || p.prof)}</text>`;
    prof = p.prof || prof;
    if (i === pts.length - 1) close(p.t);
  });
  for (const [k, axis, , c, d] of lines) {
    let path = "", pen = false;
    pts.forEach((p, i) => { if (p[k] == null || (i && p.t - pts[i - 1].t > step * 2)) pen = false; if (p[k] == null) return; path += `${pen ? "L" : "M"}${x(p.t).toFixed(1)},${(axis === "t" ? yT : yS)(p[k]).toFixed(1)}`; pen = true; });
    g += `<path d="${path}" fill="none" stroke="${c}" stroke-width="1.75" stroke-dasharray="${d}" stroke-linejoin="round"/>`;
  }
  if (!pts.length) g += `<text x="${W / 2}" y="${H / 2}" text-anchor="middle">${translate("Collecting readings…")}</text>`;
  g += `<line id="f-cross" class="axis" y1="${t}" y2="${H - b}" style="display:none"/>`;
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.innerHTML = g;
  flGeo = { pts, x, lines, W };
  if (flHover != null) flPoint(flHover);
  if ($("#f-table").open) flTable();
}
function flPoint(mx) {
  if (!flGeo?.pts.length) return;
  const p = flGeo.pts.reduce((a, b) => Math.abs(flGeo.x(b.t) - mx) < Math.abs(flGeo.x(a.t) - mx) ? b : a), X = flGeo.x(p.t), tip = $("#f-ctip"), c = $("#f-cross");
  c.style.display = ""; c.setAttribute("x1", X); c.setAttribute("x2", X);
  tip.innerHTML = `<div class="t">${flWhen(p.t)}</div>` + flGeo.lines.map(([k, a, n]) => `<div><span>${translate(n)}</span><span>${p[k] == null ? "—" : a === "t" ? flDeg(p[k]) : flPct(p[k])}</span></div>`).join("") +
    (p.prof ? `<div><span>${translate("Profile")}</span><span>${esc(fl.config.profiles[p.prof]?.name || p.prof)}</span></div>` : "") + (p.alarm ? `<div><span>${translate("State")}</span><span>${translate(FL_PHASES[p.alarm]?.[1] || p.alarm)}</span></div>` : "");
  tip.style.display = "block";
  tip.style.left = (X > flGeo.W / 2 ? X - tip.offsetWidth - 12 : X + 12) + "px";
}
$("#f-chart").addEventListener("pointermove", e => { flHover = e.clientX - $("#f-chart").getBoundingClientRect().left; flPoint(flHover); });
$("#f-chart").addEventListener("pointerleave", () => { flHover = null; $("#f-ctip").style.display = "none"; const c = $("#f-cross"); if (c) c.style.display = "none"; });
$("#f-table").addEventListener("toggle", () => { if ($("#f-table").open) flTable(); });
function flTable() {
  const { pts, lines } = flGeo, every = Math.max(1, Math.ceil(pts.length / 40)), rows = pts.filter((_, i) => (pts.length - 1 - i) % every === 0).reverse();
  setHTML($("#f-tbody"), `<table><thead><tr><th>${translate("Time")}</th>${lines.map(([, , n]) => `<th class="r">${translate(n)}</th>`).join("")}<th>${translate("Profile")}</th></tr></thead><tbody>${rows.map(p => `<tr><td>${flWhen(p.t)}</td>${lines.map(([k, a]) => `<td class="r">${p[k] == null ? "—" : a === "t" ? flDeg(p[k]) : flPct(p[k])}</td>`).join("")}<td>${esc(fl.config.profiles[p.prof]?.name || p.prof || "")}</td></tr>`).join("")}</tbody></table>`);
}
function flLeave() { fl = null; flDraft = null; flDirty = false; flTouched = false; flProfile = null; flCurve = 0; delete $("#f-profile").dataset.set; $("#f-save").hidden = true; for (const s of Object.values(flPreviews)) $(s).textContent = ""; }
flShow("profiles");
