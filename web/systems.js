// The Systems page: other Fan Control installations shown here, who may read this one, and its passwords.
let sysList = null, sysLook = null;

async function renderSystems() {
  const r = await api("/api/systems");
  if (r.status === 401) return location.replace("/login");
  if (!r.ok) return;
  sysList = await r.json();
  await loadIntegrations();
  renderTokens("hub");
  renderTokens("thermal");
  drawSystems();
  $("#sy-ca").hidden = !sysList.ca;
  $("#sy-pin-row").hidden = !sysList.fingerprint;
  $("#sy-pin").textContent = sysList.fingerprint?.match(/../g).join(":") || "";
  $("#sy-thermal").textContent = `curl -H "Authorization: Bearer <token>" ${location.origin}/api/v1/thermal`;
}

function drawSystems() {
  if (!sysList) return;
  const admin = overview?.role === "admin", list = overview?.agents || sysList.systems;
  setHTML($("#sy-list"), list.map(a => `<li><span class="dot ${a.ok ? "ok" : "bad"}"></span><span class="nm"><b>${esc(a.name)}</b><small>${esc(a.url)}${a.version ? ` · ${esc(/^\d/.test(a.version) ? "v" + a.version : a.version)}` : ""} · ${a.servers} ${translate(a.servers === 1 ? "server" : "servers")}</small>
      ${a.error ? `<small class="bad">${esc(translate(a.error))}</small>` : ""}</span>
      <a class="inline-btn" href="${esc(a.url)}" target="_blank" rel="noopener">${translate("Its own page")}</a>
      ${admin ? `<button class="inline-btn" data-gone="${esc(a.id)}" data-name="${esc(a.name)}">${translate("Remove")}</button>` : ""}</li>`).join("") || `<li class="none">${translate("No other systems yet.")}</li>`);
}
$("#sy-list").addEventListener("click", async e => {
  const b = e.target.closest("[data-gone]");
  if (!b || !confirm(translate(`Remove ${b.dataset.name} from this dashboard? It goes on looking after its own fans.`))) return;
  const r = await api(`/api/systems/${b.dataset.gone}/delete`, {});
  if (!r.ok) return toast(await failure(r), true);
  toast("System removed");
  await pollOverview();
  renderSystems();
});

$("#sy-form").onsubmit = async e => {
  e.preventDefault();
  const res = $("#sy-result"), f = e.target, bad = async r => { res.hidden = false; res.className = "result bad"; res.textContent = await failure(r); };
  $("#sy-go").disabled = true;
  try {
    if (!sysLook) {
      const r = await api("/api/systems/look", { url: f.url.value });
      if (!r.ok) return bad(r);
      sysLook = await r.json();
      f.url.value = sysLook.url;
      res.hidden = false; res.className = "result";
      res.innerHTML = sysLook.secure ? `${translate("It shows this certificate. Compare it with the one on that system (its command: rack-fan-control fingerprint).")}<br><code>${esc(sysLook.pin.match(/../g).join(":"))}</code>`
        : esc(translate("This address is not encrypted: the token would cross the network readable. Use HTTPS unless you trust every device on it."));
      $("#sy-go").textContent = translate("It matches, add it");
      return;
    }
    const r = await api("/api/systems", { name: f.name.value, url: sysLook.url, token: f.token.value, pin: sysLook.pin });
    if (!r.ok) { sysReset(); return bad(r); }
    f.reset(); sysReset(); res.hidden = true;
    toast("System added");
    await pollOverview();
    renderSystems();
  } finally { $("#sy-go").disabled = false; }
};
function sysReset() { sysLook = null; $("#sy-go").textContent = translate("Check"); }
$("#sy-form").addEventListener("input", e => { if (e.target.name === "url") { sysReset(); $("#sy-result").hidden = true; } });

$("#pw-form").onsubmit = async e => {
  e.preventDefault();
  const f = e.target;
  if (f.next.value !== f.again.value) return toast("The two new passwords are not the same", true);
  const r = await api("/api/password", { role: f.role.value, current: f.current.value, password: f.next.value });
  if (!r.ok) return toast(await failure(r), true);
  f.reset();
  toast("Password changed. Everyone else is signed out");
};
