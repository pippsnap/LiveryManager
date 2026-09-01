/* LiveryManager UI - plain ES2020, no build step, no dependencies. */

const TOKEN = new URLSearchParams(location.search).get("t") || "";

const state = {
  configured: false,
  library: null,
  info: null,
  filters: { aircraft: null, status: "all", query: "", sort: "name" },
  view: "grid",
  hideEmpty: true,
  selected: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* ---------------------------------------------------------------- api */

async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method,
    headers: { "X-LM-Token": TOKEN, ...(body ? { "Content-Type": "application/json" } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = {};
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

/* Icons come from the sprite in index.html, so nothing here fetches an asset. */
const icon = (name, cls = "ic sm") =>
  `<svg class="${cls}" viewBox="0 0 24 24"><use href="#i-${name}"/></svg>`;

function toast(message, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `<span class="led ${kind === "bad" ? "bad" : ""}"></span><span></span>`;
  el.lastChild.textContent = message;
  $("#toasts").append(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, 3200);
  setTimeout(() => el.remove(), 3600);
}

const fmtSize = (bytes) => {
  let size = Number(bytes) || 0;
  for (const unit of ["B", "KB", "MB", "GB"]) {
    if (size < 1024 || unit === "GB") return `${size.toFixed(unit === "B" || size >= 100 ? 0 : 1)} ${unit}`;
    size /= 1024;
  }
  return `${size} B`;
};

const fmtDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString("en-GB",
  { year: "2-digit", month: "short", day: "2-digit" }).toUpperCase().replace(/\./g, "") : "—";

/* ---------------------------------------------------------------- boot */

async function boot() {
  if (!TOKEN) {
    $("#boot").innerHTML = "This page needs the link printed by <code>liverymanager</code> in your terminal.";
    return;
  }
  try {
    const info = await api("/api/state");
    state.info = info;
    state.configured = info.configured;
    $("#boot").classList.add("hidden");
    if (info.configured) {
      await loadLibrary();
      showApp();
    } else {
      renderSetup(info.detected || []);
      $("#setup").classList.remove("hidden");
    }
  } catch (err) {
    $("#boot").textContent = err.message;
  }
}

async function loadLibrary(refresh = false) {
  const data = await api(`/api/library${refresh ? "?refresh=1" : ""}`);
  state.library = data.library;
}

function showApp() {
  startPending();
  renderLaunch();
  $("#setup").classList.add("hidden");
  $("#app").classList.remove("hidden");
  renderAll();
  refreshTrashCount();
}

/* ---------------------------------------------------------------- setup */

function renderSetup(detected) {
  const block = $("#detected-block");
  const list = $("#detected-list");
  if (!detected.length) {
    block.classList.add("hidden");
  } else {
    block.classList.remove("hidden");
    list.innerHTML = detected.map((d) => `
      <button class="detected" data-path="${esc(d.path)}">
        ${icon("folder", "ic lg")}
        <span>
          <div class="path">${esc(d.path)}</div>
          <div class="ver">${d.version ? "X-Plane " + esc(d.version) : "X-Plane 12 installation"}</div>
        </span>
      </button>`).join("");
    list.querySelectorAll(".detected").forEach((btn) => {
      btn.onclick = () => { $("#path-input").value = btn.dataset.path; checkPath(); };
    });
  }
}

function renderValidation(v) {
  const box = $("#validation");
  box.className = `validation ${v.ok ? "ok" : "bad"}`;
  box.innerHTML = v.checks.map((c) => {
    const cls = c.ok ? "ok" : (c.required ? "bad" : "warn");
    const mark = c.ok ? "✓" : (c.required ? "✕" : "!");
    return `<div class="check ${cls}">
      <span class="mark">${mark}</span>
      <span class="name">${esc(c.name)}</span>
      <span class="detail">${esc(c.detail)}</span>
    </div>`;
  }).join("");
  $("#save-btn").disabled = !v.ok;
}

async function checkPath() {
  const path = $("#path-input").value.trim();
  if (!path) return;
  $("#check-btn").disabled = true;
  try {
    const { validation } = await api("/api/validate", { method: "POST", body: { path } });
    $("#validation").classList.remove("hidden");
    renderValidation(validation);
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    $("#check-btn").disabled = false;
  }
}

function wireSetup() {
  $("#check-btn").onclick = checkPath;
  $("#path-input").addEventListener("keydown", (e) => { if (e.key === "Enter") checkPath(); });
  $("#redetect-btn").onclick = async () => {
    const { detected } = await api("/api/detect");
    renderSetup(detected);
    toast(detected.length ? `Found ${detected.length} installation(s).` : "No installation found.", detected.length ? "good" : "");
  };
  $("#save-btn").onclick = async () => {
    const path = $("#path-input").value.trim();
    $("#save-btn").disabled = true;
    try {
      const data = await api("/api/setup", { method: "POST", body: { path } });
      state.library = data.library;
      state.configured = true;
      state.info = await api("/api/state");
      showApp();
      toast(`Found ${data.library.stats.liveries} liveries on ${data.library.stats.aircraft} aircraft.`, "good");
    } catch (err) {
      toast(err.message, "bad");
      $("#save-btn").disabled = false;
    }
  };
}

/* ---------------------------------------------------------------- render */

function allLiveries() {
  if (!state.library) return [];
  return state.library.aircraft.flatMap((ac) => ac.liveries.map((lv) => ({ ...lv, aircraft: ac })));
}

function visibleLiveries() {
  const { aircraft, status, query, sort } = state.filters;
  let rows = allLiveries();
  if (aircraft) rows = rows.filter((lv) => lv.aircraft_id === aircraft);
  if (status === "enabled") rows = rows.filter((lv) => lv.enabled);
  if (status === "disabled") rows = rows.filter((lv) => !lv.enabled);
  if (status === "issues") rows = rows.filter((lv) => lv.issues.length);
  if (query) {
    const q = query.toLowerCase();
    rows = rows.filter((lv) =>
      lv.name.toLowerCase().includes(q) ||
      lv.aircraft_name.toLowerCase().includes(q) ||
      (lv.author || "").toLowerCase().includes(q) ||
      lv.tags.some((t) => t.toLowerCase().includes(q)));
  }
  const cmp = {
    name: (a, b) => a.name.localeCompare(b.name),
    size: (a, b) => b.size_bytes - a.size_bytes,
    modified: (a, b) => b.modified - a.modified,
    aircraft: (a, b) => a.aircraft_name.localeCompare(b.aircraft_name) || a.name.localeCompare(b.name),
  }[sort];
  return rows.sort(cmp);
}

function renderAll() {
  renderStats();
  renderFilterCounts();
  renderSidebar();
  renderResults();
}

function renderStats() {
  const s = state.library.stats;
  $("#stats").innerHTML = `
    <div class="stat"><b>${s.liveries}</b><span>liveries</span></div>
    <div class="stat"><b>${s.aircraft_with_liveries}</b><span>aircraft</span></div>
    <div class="stat"><b>${esc(s.size_human)}</b><span>on disk</span></div>
    ${s.disabled ? `<div class="stat opt"><b>${s.disabled}</b><span>stowed</span></div>` : ""}
    ${s.issues ? `<div class="stat alert"><b>${s.issues}</b><span>caution</span></div>` : ""}`;

  // The status bar carries the install facts that used to crowd the sidebar.
  $("#statusbar").innerHTML = `
    <div class="seg"><span class="led"></span>Connected</div>
    <div class="seg">Path <span class="v path">${esc(state.library.xplane_path)}</span></div>
    ${state.library.version ? `<div class="seg">Sim <span class="v">${esc(state.library.version)}</span></div>` : ""}
    <div class="seg right">Scan <span class="v">${state.library.scan_seconds}s</span></div>`;
}

/* Caution counts on the filter switch, so a problem is visible without clicking. */
function renderFilterCounts() {
  const rows = allLiveries();
  const counts = {
    all: rows.length,
    enabled: rows.filter((lv) => lv.enabled).length,
    disabled: rows.filter((lv) => !lv.enabled).length,
    issues: rows.filter((lv) => lv.issues.length).length,
  };
  $$("#status-filters .chip").forEach((chip) => {
    const n = counts[chip.dataset.status];
    let ct = chip.querySelector(".ct");
    if (!ct) { ct = document.createElement("span"); ct.className = "ct"; chip.append(ct); }
    ct.textContent = n;
  });
}

/* "Hi Def" / "Std Def" / "XP11" name a rendering variant, not an aircraft.
   All of them live in one folder and share one liveries/ directory, so the
   suffix would imply a split this app cannot show and the sim does not have. */
const VARIANT_SUFFIX = /[\s(\[-]*\b(hi[\s-]?def|std[\s-]?def|high[\s-]?def(inition)?|standard[\s-]?def(inition)?|xp1[012])\b[\s)\]]*$/i;

function stripVariant(name) {
  let out = String(name ?? "");
  // Repeat: "ToLiSs A319 XP11 Hi Def" carries two of them.
  for (let i = 0; i < 3; i++) {
    const next = out.replace(VARIANT_SUFFIX, "").trim();
    if (next === out || !next) break;
    out = next;
  }
  return out || String(name ?? "");
}

/* The group heading already names the maker, and payware is usually named
   after its developer, so both are dropped from the row to leave the model. */
function shortAircraftName(ac) {
  let name = stripVariant(ac.name);
  for (const brand of [ac.developer, ac.manufacturer]) {
    if (!brand) continue;
    const pattern = brand.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/['\u2019]/g, "['\u2019]");
    name = name.replace(new RegExp(`^\\s*${pattern}\\s*`, "i"), "");
  }
  return name.trim() || ac.name;
}

function renderSidebar() {
  const groups = new Map();
  for (const ac of state.library.aircraft) {
    if (state.hideEmpty && !ac.livery_count) continue;
    const key = ac.manufacturer || "Other";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(ac);
  }

  const total = state.library.stats.liveries;
  let html = `<button class="ac-item all ${state.filters.aircraft ? "" : "active"}" data-ac="">
      <span class="nm">All aircraft</span><span class="ct">${total}</span></button>`;

  for (const [manufacturer, list] of groups) {
    const groupLiveries = list.reduce((sum, ac) => sum + ac.livery_count, 0);
    html += `<div class="ac-group"><h3>${esc(manufacturer)}<span>${groupLiveries}</span></h3>` + list.map((ac) => {
      const issues = ac.liveries.some((lv) => lv.issues.length);
      const counts = ac.disabled_count ? `${ac.enabled_count}+${ac.disabled_count}` : `${ac.enabled_count}`;
      return `<button class="ac-item ${state.filters.aircraft === ac.id ? "active" : ""}"
                data-ac="${ac.id}" title="${esc(ac.name)} — ${esc(ac.size_human)}">
        ${issues ? '<span class="led warn"></span>' : ""}
        <span class="nm">
          <span class="t">${esc(shortAircraftName(ac))}</span>
          ${ac.developer ? `<span class="dev">${esc(ac.developer)}</span>` : ""}
        </span>
        <span class="ct">${counts}</span>
      </button>`;
    }).join("") + `</div>`;
  }

  const nav = $("#aircraft-list");
  nav.innerHTML = html;
  nav.querySelectorAll(".ac-item").forEach((btn) => {
    btn.onclick = () => { state.filters.aircraft = btn.dataset.ac || null; renderSidebar(); renderResults(); };
  });
}

function cardHTML(lv) {
  const badges = [
    lv.enabled ? "" : '<span class="badge off">stowed</span>',
    lv.issues.length ? `<span class="badge issue">${lv.issues.length} issue${lv.issues.length > 1 ? "s" : ""}</span>` : "",
    lv.tags.slice(0, 1).map((t) => `<span class="badge">${esc(t)}</span>`).join(""),
  ].join("");
  const thumb = lv.has_preview
    ? `<img loading="lazy" src="/api/thumb/${lv.id}?t=${encodeURIComponent(TOKEN)}" alt="">`
    : icon("plane", "ph");
  const led = lv.issues.length ? "warn" : (lv.enabled ? "" : "off");
  return `<article class="card ${lv.enabled ? "" : "disabled"}" data-id="${lv.id}"
           title="${esc(lv.name)}">
    <div class="thumb">${thumb}<div class="badges">${badges}</div></div>
    <span class="led ${led} card-led"></span>
    <div class="card-body">
      <div class="card-title">${esc(lv.name)}</div>
      <div class="card-ac">${esc(stripVariant(lv.aircraft_name))}</div>
    </div>
    <div class="card-meta"><span>${esc(lv.size_human)}</span><span>${fmtDate(lv.modified)}</span></div>
  </article>`;
}

function renderResults() {
  const rows = visibleLiveries();
  const box = $("#results");
  box.className = state.view === "list" ? "grid list" : "grid";

  if (!rows.length) {
    box.innerHTML = `<div class="empty">${icon("plane", "")}
      <div class="t">No liveries match these filters</div></div>`;
  } else {
    box.innerHTML = rows.map(cardHTML).join("");
    box.querySelectorAll(".card").forEach((card) => {
      card.onclick = () => openDrawer(card.dataset.id);
    });
  }

  const totalSize = rows.reduce((sum, lv) => sum + lv.size_bytes, 0);
  const mb = totalSize / 1024 / 1024;
  const size = mb > 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(0)} MB`;
  $("#result-count").innerHTML =
    `<b>${rows.length}</b> shown <span class="sep">/</span> <b>${esc(size)}</b>`;
}

/* ---------------------------------------------------------------- drawer */

function findLivery(id) {
  return allLiveries().find((lv) => lv.id === id);
}

function openDrawer(id) {
  const lv = findLivery(id);
  if (!lv) return;
  state.selected = id;

  const hero = lv.has_preview
    ? `<img class="hero" src="/api/thumb/${lv.id}?t=${encodeURIComponent(TOKEN)}" alt="">`
    : `<div class="hero ph">${icon("plane", "")}</div>`;

  $("#drawer").innerHTML = `
    <div class="drawer-head">
      ${hero}
      <button class="btn ghost icon close" data-close>${icon("close")}</button>
      <div class="titles">
        <h2>${esc(lv.name)}</h2>
        <div class="sub">${esc(stripVariant(lv.aircraft_name))}</div>
      </div>
    </div>
    <div class="drawer-body">
      <div class="drawer-section">
        <div class="status-strip ${lv.enabled ? "" : "off"}">
          <span class="led ${lv.enabled ? "" : "off"}"></span>
          ${lv.enabled ? "Active — visible in X-Plane" : "Stowed — hidden from X-Plane"}
        </div>
      </div>

      ${lv.issues.length ? `<div class="drawer-section"><div class="issue-box">
        <b>${icon("alert")}Needs attention</b>
        <ul>${lv.issues.map((i) => `<li>${esc(i)}</li>`).join("")}</ul></div></div>` : ""}

      <div class="drawer-section">
        <h3>Actions</h3>
        <div class="actions">
          <button class="btn ${lv.enabled ? "" : "primary"}" data-act="${lv.enabled ? "disable" : "enable"}">
            ${icon("power")}${lv.enabled ? "Disable" : "Enable"}
          </button>
          <button class="btn" data-act="rename">${icon("tag")}Rename</button>
          <button class="btn" data-act="reveal">${icon("folder")}Open folder</button>
          <button class="btn danger" data-act="delete">${icon("trash")}Delete</button>
        </div>
      </div>

      <div class="drawer-section">
        <h3>Details</h3>
        <dl class="kv">
          <dt>Size</dt><dd>${esc(lv.size_human)}</dd>
          <dt>Files</dt><dd>${lv.file_count} (${lv.texture_count} textures${lv.has_objects ? ", with objects/" : ""})</dd>
          <dt>Modified</dt><dd>${fmtDate(lv.modified)}</dd>
          ${lv.author ? `<dt>Author</dt><dd>${esc(lv.author)}</dd>` : ""}
          ${lv.notes.length ? `<dt>Docs</dt><dd>${lv.notes.map(esc).join(", ")}</dd>` : ""}
          <dt>Folder</dt><dd class="path">${esc(lv.path)}</dd>
        </dl>
      </div>

      ${lv.tags.length ? `<div class="drawer-section"><h3>Tags</h3>
        <div class="tagrow">${lv.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div></div>` : ""}
    </div>`;

  $("#drawer").classList.remove("hidden");
  $("#scrim").classList.remove("hidden");
  $("#drawer").querySelector("[data-close]").onclick = closeDrawer;
  $("#drawer").querySelectorAll("[data-act]").forEach((btn) => {
    btn.onclick = () => runAction(lv, btn.dataset.act, btn);
  });
}

function closeDrawer() {
  state.selected = null;
  $("#drawer").classList.add("hidden");
  $("#scrim").classList.add("hidden");
}

async function runAction(lv, action, button) {
  let body = {};
  if (action === "rename") {
    const next = prompt("New folder name for this livery:", lv.name);
    if (next === null || next.trim() === lv.name) return;
    body = { name: next };
  }
  if (action === "delete" &&
      !confirm(`Move "${lv.name}" (${lv.size_human}) to the LiveryManager trash?\n\nYou can restore it from the Trash button.`)) {
    return;
  }

  const label = button.innerHTML;
  button.disabled = true;
  button.textContent = "Working…";
  try {
    const data = await api(`/api/livery/${lv.id}/${action}`, { method: "POST", body });
    if (data.library) {
      state.library = data.library;
      renderAll();
      refreshTrashCount();
    }
    toast(data.result.message, "good");
    if (action === "reveal") {
      button.disabled = false;
      button.innerHTML = label;
      return;
    }
    // The folder moved, so the old id is gone: reopen by name or close.
    const replacement = allLiveries().find((x) => x.path === data.result.path);
    if (replacement && action !== "delete") openDrawer(replacement.id); else closeDrawer();
  } catch (err) {
    toast(err.message, "bad");
    button.disabled = false;
    button.innerHTML = label;
  }
}

/* ---------------------------------------------------------------- trash */

async function refreshTrashCount() {
  try {
    const { trash } = await api("/api/trash");
    const pill = $("#trash-count");
    pill.textContent = trash.length;
    pill.classList.toggle("hidden", trash.length === 0);
  } catch { /* trash is optional information */ }
}

async function openTrash() {
  const { trash } = await api("/api/trash");
  $("#trash-list").innerHTML = trash.length
    ? trash.map((t) => `<div class="trash-item">
        <div class="nm"><div>${esc(t.name)}</div>
          <div class="sub">${esc(t.aircraft)} · deleted ${fmtDate(t.deleted_at)}</div></div>
        <button class="btn small" data-restore="${esc(t.id)}">${icon("restore")}Restore</button>
      </div>`).join("")
    : `<div class="empty" style="min-height:150px">${icon("trash", "")}
        <div class="t">Nothing has been deleted</div></div>`;

  $("#trash-list").querySelectorAll("[data-restore]").forEach((btn) => {
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        const data = await api("/api/trash/restore", { method: "POST", body: { id: btn.dataset.restore } });
        toast(data.result.message, "good");
        await loadLibrary(true);
        renderAll();
        await openTrash();
        refreshTrashCount();
      } catch (err) { toast(err.message, "bad"); btn.disabled = false; }
    };
  });
  $("#trash-modal").classList.remove("hidden");
}

/* ---------------------------------------------------------------- wiring */

function wireApp() {
  let searchTimer;
  $("#search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { state.filters.query = e.target.value.trim(); renderResults(); }, 120);
  });

  $$("#status-filters .chip").forEach((chip) => {
    chip.onclick = () => {
      $$("#status-filters .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.filters.status = chip.dataset.status;
      renderResults();
    };
  });

  $$(".viewtoggle .chip").forEach((chip) => {
    chip.onclick = () => {
      $$(".viewtoggle .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      state.view = chip.dataset.view;
      renderResults();
    };
  });

  $("#sort").onchange = (e) => { state.filters.sort = e.target.value; renderResults(); };
  $("#hide-empty").onchange = (e) => { state.hideEmpty = e.target.checked; renderSidebar(); };

  $("#rescan-btn").onclick = async () => {
    const btn = $("#rescan-btn");
    const label = btn.innerHTML;
    btn.disabled = true;
    btn.textContent = "Scanning…";
    try {
      await loadLibrary(true);
      renderAll();
      toast(`Rescanned: ${state.library.stats.liveries} liveries in ${state.library.scan_seconds}s.`, "good");
    } catch (err) { toast(err.message, "bad"); }
    btn.disabled = false;
    btn.innerHTML = label;
  };

  $("#settings-btn").onclick = async () => {
    const { detected } = await api("/api/detect");
    renderSetup(detected);
    $("#path-input").value = state.library ? state.library.xplane_path : "";
    $("#validation").classList.add("hidden");
    $("#save-btn").disabled = true;
    $("#app").classList.add("hidden");
    $("#setup").classList.remove("hidden");
  };

  $("#trash-btn").onclick = openTrash;
  $("#purge-btn").onclick = async () => {
    if (!confirm("Permanently delete everything in the trash? This cannot be undone.")) return;
    try {
      const data = await api("/api/trash/purge", { method: "POST", body: {} });
      toast(data.result.message, "good");
      await openTrash();
      refreshTrashCount();
    } catch (err) { toast(err.message, "bad"); }
  };

  $("#scrim").onclick = closeDrawer;
  $$("[data-close]").forEach((btn) => {
    btn.onclick = () => btn.closest(".modal").classList.add("hidden");
  });
  $$(".modal").forEach((modal) => {
    modal.onclick = (e) => { if (e.target === modal) modal.classList.add("hidden"); };
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && document.activeElement.tagName !== "INPUT") {
      e.preventDefault();
      $("#search").focus();
    }
    if (e.key === "Escape") {
      closeDrawer();
      $$(".modal").forEach((modal) => modal.classList.add("hidden"));
    }
  });
}

wireSetup();
wireApp();
boot();

/* ------------------------------------------------------- get liveries

   Two ways in, because the sources differ:

   * a catalogue the app indexes itself (x-plane.to), browsed here and opened
     in the browser to download - that site gates its own transfers;
   * anything the user already has: a direct link we can fetch, or the archive
     they downloaded, dropped straight onto this panel.

   Both end at the same place: a staged pack, matched against the fleet, that
   is only written into the aircraft folder when Install is pressed.
*/

const dl = { listings: [], staged: [], thread: null, watching: null, timer: null,
             owned: "1", query: "", busy: false };

function dlCardHTML(item) {
  const fit = item.matches && item.matches[0];
  const badge = item.is_new ? `<span class="tag new">NEW</span>` : "";
  const fitLine = fit
    ? `<span class="fit ok">${icon("plane", "ic xs")}${esc(fit.aircraft_name)}</span>`
    : `<span class="fit none">no aircraft matched</span>`;
  const thumb = item.thumbnail
    ? `<img src="${esc(item.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">`
    : `<div class="noimg">${icon("box", "ic")}</div>`;

  return `<article class="dl-card">
    <div class="dl-thumb">${thumb}${badge}</div>
    <div class="dl-body">
      <div class="dl-title">${esc(item.title)}</div>
      <div class="dl-meta">
        <span class="tag">${esc(item.aircraft_tag || "—")}</span>
        ${fitLine}
      </div>
      <div class="dl-sub">
        <span>${esc(item.size_human || "—")}</span><span class="sep">·</span>
        <span>${esc(item.author || "unknown")}</span><span class="sep">·</span>
        <span>${item.downloads} downloads</span>
      </div>
    </div>
    <div class="dl-actions">
      <a class="btn small" href="${esc(item.url)}" target="_blank" rel="noopener noreferrer"
         data-intent="${fit ? esc(fit.aircraft_id) : ""}"
         title="Open the download page - the download will be picked up automatically">${icon("external")}Open</a>
    </div>
  </article>`;
}

function stagedHTML(pack) {
  const options = (state.library ? state.library.aircraft : [])
    .map((ac) => `<option value="${esc(ac.id)}">${esc(ac.name)}</option>`).join("");

  return pack.candidates.map((cand, index) => {
    const fit = pack.matches && pack.matches[0];
    const notes = index === 0 && pack.notes.length
      ? `<div class="staged-notes">${pack.notes.map((n) => esc(n)).join(" · ")}</div>` : "";
    return `<div class="staged-row" data-staged="${esc(pack.id)}" data-candidate="${esc(cand.name)}">
      <div class="staged-icon">${icon("box", "ic")}</div>
      <div class="staged-main">
        <div class="staged-name">${esc(cand.name)}</div>
        <div class="staged-sub">
          ${esc(pack.label)} <span class="sep">·</span>
          ${cand.texture_count} textures <span class="sep">·</span>
          ${fmtSize(cand.size_bytes)}
        </div>${notes}
      </div>
      <select class="select staged-aircraft" title="Install into">
        <option value="">Choose aircraft…</option>${options}
      </select>
      <button class="btn primary small" data-install>Install</button>
      <button class="btn ghost icon" data-discard title="Discard">${icon("close")}</button>
    </div>`;
  }).join("");
}

function renderStaged() {
  const box = $("#dl-staged");
  box.innerHTML = dl.staged.map(stagedHTML).join("");
  box.classList.toggle("hidden", dl.staged.length === 0);

  box.querySelectorAll(".staged-row").forEach((row) => {
    const pack = dl.staged.find((p) => p.id === row.dataset.staged);
    const select = row.querySelector(".staged-aircraft");
    // Preselect the best guess, but leave it a guess the user can override.
    if (pack && pack.matches && pack.matches[0]) select.value = pack.matches[0].aircraft_id;

    row.querySelector("[data-install]").onclick = async (event) => {
      if (!select.value) { toast("Pick which aircraft this livery is for.", "bad"); return; }
      const button = event.currentTarget;
      button.disabled = true;
      button.textContent = "Installing…";
      try {
        const data = await api(`/api/staged/${pack.id}/install`, {
          method: "POST",
          body: { aircraft_id: select.value, candidate: row.dataset.candidate },
        });
        toast(data.result.message, "good");
        dl.staged = data.staged;
        state.library = data.library;
        renderAll();
        renderStaged();
      } catch (err) {
        toast(err.message, "bad");
        button.disabled = false;
        button.textContent = "Install";
      }
    };

    row.querySelector("[data-discard]").onclick = async () => {
      try {
        const data = await api(`/api/staged/${pack.id}/discard`, { method: "POST", body: {} });
        dl.staged = data.staged;
        renderStaged();
      } catch (err) { toast(err.message, "bad"); }
    };
  });
}

function renderCatalogue() {
  $("#dl-list").innerHTML = dl.listings.length
    ? dl.listings.map(dlCardHTML).join("")
    : `<div class="empty" style="min-height:180px">${icon("download", "")}
        <div class="t">Nothing indexed yet</div>
        <div class="s">Press “Check for new” to read the listings from X-Plane.to.</div></div>`;
  $("#dl-count").innerHTML = `<b>${dl.listings.length}</b> listings`;
  $("#dl-list").querySelectorAll("[data-intent]").forEach((link) => {
    link.addEventListener("click", () => {
      // Fire and forget: the browser is navigating away in the same moment.
      api("/api/intent", { method: "POST", body: { aircraft_id: link.dataset.intent } })
        .catch(() => {});
    });
  });
}

async function loadCatalogue() {
  const params = new URLSearchParams({ owned: dl.owned, limit: "60" });
  if (dl.query) params.set("q", dl.query);
  const data = await api(`/api/catalogue?${params}`);
  dl.listings = data.listings;
  const stats = data.stats;
  $("#dl-readout").innerHTML =
    `<b>${stats.listings}</b> indexed <span class="sep">·</span> ${esc(stats.sources.join(", "))}`
    + (stats.refreshed_at ? ` <span class="sep">·</span> ${fmtDate(stats.refreshed_at)}` : "");
  renderCatalogue();
  refreshNewCount(stats.new);
}

function renderPendingBadge() {
  const waiting = dl.staged.reduce((total, pack) => total + pack.candidates.length, 0);
  const pill = $("#new-count");
  if (waiting) {
    // A pack sitting in staging is actionable, so it outranks "new listings".
    pill.textContent = waiting;
    pill.classList.add("waiting");
    pill.classList.remove("hidden");
    $("#downloads-btn").title = `${waiting} livery(s) downloaded and ready to install`;
    return;
  }
  pill.classList.remove("waiting");
  refreshNewCount(dl.newCount || 0);
  $("#downloads-btn").title = "Find and install liveries";
}

function refreshNewCount(count) {
  dl.newCount = count;
  if (dl.staged.length) return;
  const pill = $("#new-count");
  pill.textContent = count;
  pill.classList.toggle("hidden", !count);
}

async function stageFrom(request) {
  if (dl.busy) return;
  dl.busy = true;
  $("#dl-intake").classList.add("busy");
  try {
    const data = await request();
    if (data.thread) {
      dl.thread = data.thread;
      renderThread();
      toast(`${data.thread.count} livery link(s) found in that page.`, "good");
      return;
    }
    dl.staged = [data.staged, ...dl.staged];
    renderStaged();
    $("#dl-url").value = "";
    toast(`Ready to install: ${data.staged.candidates.length} livery(s) found.`, "good");
  } catch (err) {
    toast(err.message, "bad");
  } finally {
    dl.busy = false;
    $("#dl-intake").classList.remove("busy");
  }
}

/* A saved thread page comes back as a list of links, not a staged pack. */
function renderThread() {
  const box = $("#dl-thread");
  const thread = dl.thread;
  box.classList.toggle("hidden", !thread);
  if (!thread) return;

  box.innerHTML = `<div class="thread-head">
      <span>${thread.count} livery link(s)${thread.subject ? ` · ${esc(thread.subject)}` : ""}</span>
      <button class="btn ghost small" data-thread-clear>${icon("close")}Clear</button>
    </div>` + thread.links.map((link, index) => {
    const fit = link.matches && link.matches[0];
    const action = link.browser_only
      ? `<a class="btn small" href="${esc(link.url)}" target="_blank" rel="noopener noreferrer"
            title="This host only serves downloads to a browser">${icon("external")}Open</a>`
      : `<button class="btn primary small" data-thread-fetch="${index}">Fetch</button>`;
    return `<div class="thread-row">
      <div class="thread-main">
        <div class="thread-name">${esc(link.title)}</div>
        <div class="thread-sub">${esc(new URL(link.url).hostname)}
          ${fit ? `<span class="sep">·</span><span class="fit ok">${esc(fit.aircraft_name)}</span>` : ""}
        </div>
      </div>${action}
    </div>`;
  }).join("");

  box.querySelector("[data-thread-clear]").onclick = async () => {
    try { await api("/api/staged/000000000000/clear-thread", { method: "POST", body: {} }); }
    catch { /* clearing is cosmetic */ }
    dl.thread = null;
    renderThread();
  };
  box.querySelectorAll("[data-thread-fetch]").forEach((button) => {
    button.onclick = () => {
      const link = dl.thread.links[Number(button.dataset.threadFetch)];
      button.disabled = true;
      button.textContent = "Fetching…";
      stageFrom(() => api("/api/download", { method: "POST", body: { url: link.url } }))
        .finally(() => { button.disabled = false; button.textContent = "Fetch"; });
    };
  });
}

async function uploadArchive(file) {
  await stageFrom(async () => {
    const res = await fetch("/api/upload", {
      method: "POST",
      headers: { "X-LM-Token": TOKEN, "X-LM-Filename": file.name, "Content-Type": "application/octet-stream" },
      body: file,
    });
    let data = {};
    try { data = await res.json(); } catch { /* empty body */ }
    if (!res.ok) throw new Error(data.error || `Upload failed (${res.status})`);
    return data;
  });
}

function renderWatchbar() {
  const watch = dl.watching;
  if (!watch) return;
  const where = watch.folder || "no downloads folder found";
  const live = watch.enabled && watch.active;
  $("#watchbar").innerHTML = `
    <span class="led ${live ? "on" : ""}"></span>
    <span class="watch-text">${live
      ? `Watching <code>${esc(where)}</code> — download anywhere and it appears here`
      : `Not watching the downloads folder`}</span>
    <label class="mini-toggle"><input type="checkbox" id="watch-on" ${watch.enabled ? "checked" : ""}> watch</label>
    <label class="mini-toggle"><input type="checkbox" id="watch-auto" ${watch.auto_install ? "checked" : ""}> install automatically</label>`;

  const save = async (body) => {
    try { applyPending(await api("/api/watch", { method: "POST", body })); }
    catch (err) { toast(err.message, "bad"); }
  };
  $("#watch-on").onchange = (e) => save({ enabled: e.target.checked });
  $("#watch-auto").onchange = (e) => save({ auto_install: e.target.checked });
}

/* One shape of reply drives staged packs, thread links and the watcher. */
function applyPending(data) {
  dl.staged = data.staged;
  dl.thread = data.thread;
  dl.watching = data.watching;
  renderStaged();
  renderThread();
  renderWatchbar();
  renderPendingBadge();
  (data.events || []).forEach((event) => {
    if (event.error) toast(`${event.file}: ${event.error}`, "bad");
    else if (event.installed) toast(event.installed, "good");
    else toast(`${event.file} is ready to install.`, "good");
  });
  if ((data.events || []).some((e) => e.installed)) loadLibrary(true).then(renderAll);
  return data;
}

/* Poll whether or not the panel is open. A livery that lands in the downloads
   folder has to be noticed even when the user is looking at their library. */
function startPending() {
  if (dl.timer) return;
  const tick = async () => {
    try { applyPending(await api("/api/staged")); } catch { /* transient */ }
  };
  dl.timer = setInterval(tick, 4000);
  tick();
}

function stopPending() {
  clearInterval(dl.timer);
  dl.timer = null;
}

async function openDownloads() {
  $("#dl-modal").classList.remove("hidden");
  try {
    // Anything imported or downloaded earlier is still on the server.
    applyPending(await api("/api/staged"));
    startPending();
    await loadCatalogue();
  } catch (err) { toast(err.message, "bad"); }
}

function renderLaunch() {
  const status = (state.info && state.info.xplane) || {};
  const button = $("#launch-btn");
  button.classList.toggle("hidden", !status.available);
  button.classList.toggle("running", !!status.running);
  button.disabled = !!status.running;
  button.title = status.running
    ? "X-Plane is already running"
    : `Start ${status.executable || "X-Plane 12"}`;
  button.lastChild.textContent = status.running ? "Flying" : "Fly";
}

function wireLaunch() {
  $("#launch-btn").onclick = async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const data = await api("/api/launch", { method: "POST", body: {} });
      toast(data.result.message, "good");
      state.info.xplane = data.xplane;
    } catch (err) {
      toast(err.message, "bad");
    }
    renderLaunch();
    // X-Plane takes a while to show up as a process; re-check shortly after.
    setTimeout(refreshXplaneStatus, 8000);
  };
  renderLaunch();
  setInterval(refreshXplaneStatus, 30000);
}

async function refreshXplaneStatus() {
  try {
    const info = await api("/api/state");
    // boot() may not have filled state.info in yet: this runs on its own timer.
    state.info = { ...(state.info || {}), xplane: info.xplane };
    renderLaunch();
  } catch { /* the button simply keeps its last state */ }
}

function wireDownloads() {
  $("#downloads-btn").onclick = openDownloads;
  // Deep link, so the panel can be opened straight from a bookmark.
  if (location.hash === "#get") setTimeout(openDownloads, 300);

  $("#dl-refresh").onclick = async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    const label = button.innerHTML;
    button.textContent = "Checking…";
    try {
      const data = await api("/api/catalogue/refresh", { method: "POST", body: { limit: 100 } });
      toast(data.added.length ? `${data.added.length} new listing(s).` : "Nothing new.", "good");
      await loadCatalogue();
    } catch (err) { toast(err.message, "bad"); }
    button.disabled = false;
    button.innerHTML = label;
  };

  $("#dl-fetch").onclick = () => {
    const url = $("#dl-url").value.trim();
    if (!url) { toast("Paste a download link first.", "bad"); return; }
    stageFrom(() => api("/api/download", { method: "POST", body: { url } }));
  };
  $("#dl-url").addEventListener("keydown", (e) => { if (e.key === "Enter") $("#dl-fetch").click(); });

  $("#dl-pick").onclick = () => $("#dl-file").click();
  $("#dl-file").onchange = (e) => { if (e.target.files[0]) uploadArchive(e.target.files[0]); };

  let searchTimer;
  $("#dl-search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    dl.query = e.target.value.trim();
    searchTimer = setTimeout(() => loadCatalogue().catch((err) => toast(err.message, "bad")), 150);
  });

  $$("#dl-scope .chip").forEach((chip) => {
    chip.onclick = () => {
      $$("#dl-scope .chip").forEach((c) => c.classList.remove("active"));
      chip.classList.add("active");
      dl.owned = chip.dataset.owned;
      loadCatalogue().catch((err) => toast(err.message, "bad"));
    };
  });

  // Dropping the archive you just downloaded is the whole point of the panel.
  const card = $("#dl-modal .modal-card");
  ["dragenter", "dragover"].forEach((type) => card.addEventListener(type, (e) => {
    e.preventDefault();
    card.classList.add("dropping");
  }));
  ["dragleave", "drop"].forEach((type) => card.addEventListener(type, (e) => {
    e.preventDefault();
    if (type === "drop" || e.target === card) card.classList.remove("dropping");
  }));
  card.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (file) uploadArchive(file);
  });
}

wireDownloads();
wireLaunch();
