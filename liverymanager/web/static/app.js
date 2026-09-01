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

function toast(message, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  $("#toasts").append(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .3s"; }, 3200);
  setTimeout(() => el.remove(), 3600);
}

const fmtDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString(undefined,
  { year: "numeric", month: "short", day: "numeric" }) : "—";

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
        <span style="font-size:20px">📁</span>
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
  renderSidebar();
  renderResults();
}

function renderStats() {
  const s = state.library.stats;
  $("#stats").innerHTML = `
    <div class="stat"><b>${s.liveries}</b><span>liveries</span></div>
    <div class="stat"><b>${s.aircraft_with_liveries}</b><span>aircraft</span></div>
    <div class="stat"><b>${esc(s.size_human)}</b><span>on disk</span></div>
    ${s.disabled ? `<div class="stat"><b>${s.disabled}</b><span>disabled</span></div>` : ""}
    ${s.issues ? `<div class="stat"><b style="color:var(--warn)">${s.issues}</b><span>issues</span></div>` : ""}`;

  $("#install-info").innerHTML = `
    <div class="p">${esc(state.library.xplane_path)}</div>
    ${state.library.version ? `<div>X-Plane ${esc(state.library.version)}</div>` : ""}
    <div>scanned in ${state.library.scan_seconds}s</div>`;
}

function renderSidebar() {
  const groups = new Map();
  for (const ac of state.library.aircraft) {
    if (state.hideEmpty && !ac.livery_count) continue;
    const key = ac.publisher || "Other";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(ac);
  }

  const total = state.library.stats.liveries;
  let html = `<button class="ac-item ${state.filters.aircraft ? "" : "active"}" data-ac="">
      <span class="nm">All aircraft</span><span class="ct">${total}</span></button>`;

  for (const [publisher, list] of groups) {
    html += `<div class="ac-group"><h3>${esc(publisher)}</h3>` + list.map((ac) => {
      const issues = ac.liveries.some((lv) => lv.issues.length);
      const counts = ac.disabled_count ? `${ac.enabled_count}+${ac.disabled_count}` : `${ac.enabled_count}`;
      return `<button class="ac-item ${state.filters.aircraft === ac.id ? "active" : ""}"
                data-ac="${ac.id}" title="${esc(ac.name)} — ${esc(ac.size_human)}">
        ${issues ? '<span class="dot"></span>' : ""}
        <span class="nm">${esc(ac.name)}</span>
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
    lv.enabled ? "" : '<span class="badge off">disabled</span>',
    lv.issues.length ? `<span class="badge issue">${lv.issues.length} issue${lv.issues.length > 1 ? "s" : ""}</span>` : "",
    lv.tags.slice(0, 1).map((t) => `<span class="badge">${esc(t)}</span>`).join(""),
  ].join("");
  const thumb = lv.has_preview
    ? `<img loading="lazy" src="/api/thumb/${lv.id}?t=${encodeURIComponent(TOKEN)}" alt="">`
    : "✈";
  return `<article class="card ${lv.enabled ? "" : "disabled"}" data-id="${lv.id}">
    <div class="thumb">${thumb}<div class="badges">${badges}</div></div>
    <div class="card-body">
      <div class="card-title">${esc(lv.name)}</div>
      <div class="card-ac">${esc(lv.aircraft_name)}</div>
      <div class="card-meta"><span>${esc(lv.size_human)}</span><span>${fmtDate(lv.modified)}</span></div>
    </div>
  </article>`;
}

function renderResults() {
  const rows = visibleLiveries();
  const box = $("#results");
  box.className = state.view === "list" ? "grid list" : "grid";

  if (!rows.length) {
    box.innerHTML = `<div class="empty"><div style="font-size:34px">✈</div>
      <div>No liveries match these filters.</div></div>`;
  } else {
    box.innerHTML = rows.map(cardHTML).join("");
    box.querySelectorAll(".card").forEach((card) => {
      card.onclick = () => openDrawer(card.dataset.id);
    });
  }

  const totalSize = rows.reduce((sum, lv) => sum + lv.size_bytes, 0);
  const mb = totalSize / 1024 / 1024;
  const size = mb > 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(0)} MB`;
  $("#result-count").textContent = `${rows.length} liveries · ${size}`;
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
    : `<div class="hero" style="display:grid;place-items:center;font-size:44px;color:var(--text-faint)">✈</div>`;

  $("#drawer").innerHTML = `
    <div class="drawer-head">
      ${hero}
      <button class="btn ghost close" data-close>✕</button>
    </div>
    <div class="drawer-body">
      <div>
        <h2>${esc(lv.name)}</h2>
        <div class="muted" style="margin-top:4px">${esc(lv.aircraft_name)}</div>
      </div>

      ${lv.issues.length ? `<div class="issue-box"><b>Needs attention</b>
        <ul>${lv.issues.map((i) => `<li>${esc(i)}</li>`).join("")}</ul></div>` : ""}

      <div class="actions">
        <button class="btn ${lv.enabled ? "" : "primary"}" data-act="${lv.enabled ? "disable" : "enable"}">
          ${lv.enabled ? "Disable" : "Enable"}
        </button>
        <button class="btn" data-act="rename">Rename</button>
        <button class="btn" data-act="reveal">Open folder</button>
        <button class="btn danger" data-act="delete">Delete</button>
      </div>

      <dl class="kv">
        <dt>Status</dt><dd>${lv.enabled ? "Visible in X-Plane" : "Hidden from X-Plane"}</dd>
        <dt>Size</dt><dd>${esc(lv.size_human)}</dd>
        <dt>Files</dt><dd>${lv.file_count} (${lv.texture_count} textures${lv.has_objects ? ", with objects/" : ""})</dd>
        <dt>Modified</dt><dd>${fmtDate(lv.modified)}</dd>
        ${lv.author ? `<dt>Author</dt><dd>${esc(lv.author)}</dd>` : ""}
        ${lv.notes.length ? `<dt>Docs</dt><dd>${lv.notes.map(esc).join(", ")}</dd>` : ""}
        <dt>Folder</dt><dd class="path">${esc(lv.path)}</dd>
      </dl>

      ${lv.tags.length ? `<div class="tagrow">${lv.tags.map((t) => `<span class="tag">${esc(t)}</span>`).join("")}</div>` : ""}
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

  const label = button.textContent;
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
      button.textContent = label;
      return;
    }
    // The folder moved, so the old id is gone: reopen by name or close.
    const replacement = allLiveries().find((x) => x.path === data.result.path);
    if (replacement && action !== "delete") openDrawer(replacement.id); else closeDrawer();
  } catch (err) {
    toast(err.message, "bad");
    button.disabled = false;
    button.textContent = label;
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
        <button class="btn small" data-restore="${esc(t.id)}">Restore</button>
      </div>`).join("")
    : `<p class="muted" style="padding:20px 0">Nothing has been deleted.</p>`;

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

  $("#rescan-btn").onclick = async (e) => {
    e.target.disabled = true;
    e.target.textContent = "Scanning…";
    try {
      await loadLibrary(true);
      renderAll();
      toast(`Rescanned: ${state.library.stats.liveries} liveries in ${state.library.scan_seconds}s.`, "good");
    } catch (err) { toast(err.message, "bad"); }
    e.target.disabled = false;
    e.target.textContent = "Rescan";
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
    btn.onclick = () => $("#trash-modal").classList.add("hidden");
  });
  $("#trash-modal").onclick = (e) => {
    if (e.target.id === "trash-modal") $("#trash-modal").classList.add("hidden");
  };

  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && document.activeElement.tagName !== "INPUT") {
      e.preventDefault();
      $("#search").focus();
    }
    if (e.key === "Escape") {
      closeDrawer();
      $("#trash-modal").classList.add("hidden");
    }
  });
}

wireSetup();
wireApp();
boot();
