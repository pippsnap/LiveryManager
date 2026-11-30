/* The pilot's side of LiveryManager: dashboard, SimBrief, logbook, fleet,
   settings. Plain ES2020 on top of the helpers in app.js (api, esc, icon,
   toast, state, showView). The server does the tracking; this file only
   draws what /api/live, /api/logbook, /api/fleet and /api/simbrief say.

   Everything here re-renders from server payloads: the logbook and fleet
   are reloaded after anything changes them, so there is no client-side copy
   to drift out of step. */

const ops = {
  live: null,
  settings: null,
  simbrief: null,
  logbook: null,
  fleet: null,
  airports: new Map(),      // ICAO -> {lat, lon, name} | null, from /api/map/airport
  selectedFlight: null,
  liveTimer: null,
};

/* ------------------------------------------------------------ formatting */

const KG_TO_LBS = 2.20462262;
const unit = () => (ops.settings && ops.settings.weight_unit) || "kg";
const nf = (n, digits = 0) => (n == null || Number.isNaN(Number(n))) ? "—"
  : Number(n).toLocaleString("en-US", { maximumFractionDigits: digits, minimumFractionDigits: digits });
const weight = (kg, digits = 0) => kg == null ? "—"
  : `${nf(unit() === "lbs" ? kg * KG_TO_LBS : kg, digits)} ${unit()}`;
const toKg = (shown) => shown === "" || shown == null ? null
  : (unit() === "lbs" ? Number(shown) / KG_TO_LBS : Number(shown));
const fromKg = (kg) => kg == null ? "" : Math.round(unit() === "lbs" ? kg * KG_TO_LBS : kg);

function hhmm(sec) {
  if (sec == null || Number.isNaN(Number(sec))) return "—";
  const m = Math.round(Number(sec) / 60);
  return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}`;
}
const hours = (sec) => sec == null ? "—" : nf(Number(sec) / 3600, 1);
function zulu(ts) {
  if (!ts) return "—";
  const d = new Date(ts * 1000);
  return `${String(d.getUTCHours()).padStart(2, "0")}:${String(d.getUTCMinutes()).padStart(2, "0")}Z`;
}
const day = (ts) => ts ? new Date(ts * 1000).toLocaleDateString(undefined,
  { year: "numeric", month: "short", day: "numeric" }) : "—";
function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

/* Touchdown rates, as pilots grade them. */
function rating(fpm) {
  if (fpm == null) return null;
  const v = Math.abs(fpm);
  if (v < 60) return { cls: "butter", label: "Butter" };
  if (v < 180) return { cls: "smooth", label: "Smooth" };
  if (v < 300) return { cls: "firm", label: "Firm" };
  if (v < 500) return { cls: "hard", label: "Hard" };
  return { cls: "hard", label: "Very hard" };
}
const fpmClass = (fpm) => {
  const r = rating(fpm);
  return !r ? "" : (r.cls === "butter" || r.cls === "smooth" ? "good" : r.cls);
};

function nmBetween(a, b) {
  const rad = Math.PI / 180;
  const dLat = (b[0] - a[0]) * rad, dLon = (b[1] - a[1]) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a[0] * rad) * Math.cos(b[0] * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 3440.065 * Math.asin(Math.min(1, Math.sqrt(h)));
}

/* Points along the great circle, so a straight logbook entry still curves
   like a flight does on a Mercator map. */
function greatCircle(a, b, n = 48) {
  const rad = Math.PI / 180, deg = 180 / Math.PI;
  const [la1, lo1, la2, lo2] = [a[0] * rad, a[1] * rad, b[0] * rad, b[1] * rad];
  const d = 2 * Math.asin(Math.sqrt(Math.sin((la2 - la1) / 2) ** 2
    + Math.cos(la1) * Math.cos(la2) * Math.sin((lo2 - lo1) / 2) ** 2));
  if (d < 1e-6) return [a, b];
  const out = [];
  for (let i = 0; i <= n; i++) {
    const f = i / n;
    const A = Math.sin((1 - f) * d) / Math.sin(d), B = Math.sin(f * d) / Math.sin(d);
    const x = A * Math.cos(la1) * Math.cos(lo1) + B * Math.cos(la2) * Math.cos(lo2);
    const y = A * Math.cos(la1) * Math.sin(lo1) + B * Math.cos(la2) * Math.sin(lo2);
    const z = A * Math.sin(la1) + B * Math.sin(la2);
    out.push([Math.atan2(z, Math.hypot(x, y)) * deg, Math.atan2(y, x) * deg]);
  }
  return out;
}

/* Longitudes made continuous, so a flight across the date line draws as
   one line rather than a stroke across the whole world. */
function unwrap(points) {
  const out = [];
  let shift = 0;
  points.forEach((p, i) => {
    if (i) {
      const step = p[1] + shift - out[i - 1][1];
      if (step > 180) shift -= 360;
      else if (step < -180) shift += 360;
    }
    out.push([p[0], p[1] + shift]);
  });
  return out;
}

function flightLine(f) {
  if (f.path && f.path.length >= 2) return unwrap(f.path.map((p) => [p[0], p[1]]));
  if (f.origin_pos && f.destination_pos) return unwrap(greatCircle(f.origin_pos, f.destination_pos));
  return null;
}

/* ----------------------------------------------------------------- data */

async function loadSettings() { ops.settings = await api("/api/settings"); }
async function loadSimbrief() { ops.simbrief = await api("/api/simbrief"); renderPlanDot(); }
async function loadLogbook() { ops.logbook = await api("/api/logbook"); }
async function loadFleet() {
  ops.fleet = await api("/api/fleet");
  state.fleetLiveries = new Set(ops.fleet.airframes.map((a) => a.livery_id).filter(Boolean));
}

async function airport(icao) {
  if (!icao) return null;
  if (ops.airports.has(icao)) return ops.airports.get(icao);
  ops.airports.set(icao, null);
  try {
    const a = await api(`/api/map/airport?icao=${encodeURIComponent(icao)}`);
    ops.airports.set(icao, a);
    return a;
  } catch { return null; }
}

/* The flight being flown and anything the server wants said, once a second. */
function startLive() {
  if (ops.liveTimer) return;
  const tick = async () => {
    if (document.hidden) return;
    try {
      ops.live = await api("/api/live");
    } catch { return; }
    renderSimStatus();
    handleEvents(ops.live.events || []);
    if (state.view === "dashboard") renderDashFlight();
  };
  ops.liveTimer = setInterval(tick, 1000);
  tick();
}

async function handleEvents(events) {
  if (!events.length) return;
  events.forEach((e) => toast(e.message, e.kind === "error" || e.kind === "discarded" ? "bad" : "good"));
  const kinds = new Set(events.map((e) => e.kind));
  if (kinds.has("logged")) {
    await Promise.all([loadLogbook(), loadFleet()]);
    refreshVisible();
  }
  if (kinds.has("simbrief")) {
    await loadSimbrief();
    refreshVisible();
  }
}

function refreshVisible() {
  const view = state.view;
  if (view === "dashboard") renderDashboard();
  else if (view === "plan") renderPlan();
  else if (view === "logbook") renderLogbook();
  else if (view === "fleet") renderFleet();
}

function renderSimStatus() {
  const sim = (ops.live && ops.live.sim) || {};
  const box = $("#sim-status");
  const led = box.querySelector(".led");
  const text = box.querySelector(".sim-text");
  let cls = "off", label = "X-Plane not running";
  if (sim.source === "mock") { cls = ""; label = "Simulated flight"; }
  else if (sim.connected && !sim.stale) { cls = ""; label = sim.paused ? "X-Plane · paused" : "X-Plane connected"; }
  else if (sim.connected) { cls = "warn"; label = "X-Plane · no data"; }
  led.className = `led ${cls}`;
  text.textContent = label;
  // Connected is running, whatever the process check thought.
  const running = sim.source !== "mock" && sim.connected;
  if (state.info && state.info.xplane && state.info.xplane.running !== running && running) {
    state.info.xplane.running = true;
    renderLaunch();
  }
  box.title = sim.note || label;
  const phase = ops.live && ops.live.tracker && ops.live.tracker.phase;
  $("#nav-sub").textContent = ops.live && ops.live.tracker.flight
    ? `In flight · ${PHASE_LABEL[phase] || phase}` : "Flight companion";
}

function renderPlanDot() {
  const pending = ops.simbrief && ops.simbrief.pending;
  $("#nav-plan-dot").classList.toggle("hidden", !pending);
}

/* ------------------------------------------------------------- dashboard */

const PHASES = ["preflight", "taxi_out", "takeoff", "climb", "cruise", "descent", "approach", "landed", "taxi_in", "arrived"];
const PHASE_LABEL = {
  idle: "Waiting", preflight: "Preflight", taxi_out: "Taxi out", takeoff: "Takeoff", climb: "Climb",
  cruise: "Cruise", descent: "Descent", approach: "Approach", landed: "Landed", taxi_in: "Taxi in",
  arrived: "Arrived",
};

function renderDashboard() {
  const hour = new Date().getHours();
  $("#dash-greeting").textContent = `${hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening"}. Your flight at a glance.`;
  renderDashFlight();
  renderDashPlan();
  renderDashLogbook();
}

function routeEnds() {
  const live = ops.live || {};
  const flight = live.tracker && live.tracker.flight;
  const route = live.route || {};
  const brief = ops.simbrief && ops.simbrief.briefing;
  const here = !flight && live.here ? live.here.icao : null;
  const origin = (flight && flight.origin && flight.origin.icao) || here || route.origin
    || (brief && brief.origin && brief.origin.icao);
  const dest = route.dest || (brief && brief.destination && brief.destination.icao);
  return { origin, dest, brief };
}

function renderDashFlight() {
  const box = $("#dash-flight");
  const live = ops.live;
  if (!live) { box.innerHTML = `<div class="empty-note">Connecting…</div>`; return; }
  const sim = live.sim || {};
  const tracker = live.tracker || {};
  const flight = tracker.flight;
  const { origin, dest, brief } = routeEnds();
  const briefMatches = brief && brief.origin && brief.origin.icao === origin;
  const simUp = sim.connected && !sim.stale;

  const o = airportCached(origin), d = airportCached(dest);
  let progress = null;
  if (o && d && sim.lat != null && flight && tracker.phase !== "preflight") {
    const total = nmBetween([o.lat, o.lon], [d.lat, d.lon]);
    const togo = nmBetween([sim.lat, sim.lon], [d.lat, d.lon]);
    if (total > 1) progress = Math.max(0, Math.min(1, 1 - togo / total));
    if (tracker.phase === "arrived") progress = 1;
  }

  const phaseIdx = PHASES.indexOf(tracker.phase);
  const steps = PHASES.map((p, i) => `<div class="ph ${i < phaseIdx ? "done" : ""} ${i === phaseIdx ? "now" : ""}">${PHASE_LABEL[p]}</div>`).join("");

  const chips = [];
  if (briefMatches && brief.flightNumber) chips.push(`<span class="chip-tag accent"><b>${esc(brief.flightNumber)}</b></span>`);
  if (live.airframe) chips.push(`<span class="chip-tag">${icon("plane", "ic xs")}<b>${esc(live.airframe.registration)}</b>${esc(live.airframe.type || "")}</span>`);
  else if (sim.tail) chips.push(`<span class="chip-tag">${icon("plane", "ic xs")}<b>${esc(sim.tail)}</b>${esc(sim.acfIcao || "")}</span>`);
  if (sim.model || sim.acf) chips.push(`<span class="chip-tag">${esc(sim.model || sim.acf)}</span>`);
  if (!live.tracking) chips.push(`<span class="chip-tag" style="color:var(--amber)">Logging off</span>`);

  const used = flight && flight.fuel_used_kg;
  const tile = (k, v, u = "", dim = false) => `<div class="tile ${dim ? "dim" : ""}"><div class="k">${k}</div><div class="v">${v}${u ? `<small>${u}</small>` : ""}</div></div>`;
  const tiles = simUp || flight ? [
    tile("Phase", esc(PHASE_LABEL[tracker.phase] || "—")),
    tile("Altitude", nf(sim.altFt), "ft", !simUp),
    tile("Ground speed", nf(sim.gsKt), "kt", !simUp),
    tile("Vertical speed", nf(sim.vsFpm), "fpm", !simUp),
    tile("Fuel on board", sim.fuelKg == null ? "—" : weight(sim.fuelKg).replace(/ \w+$/, ""), unit(), !simUp),
    tile("Fuel used", used == null ? "—" : weight(used).replace(/ \w+$/, ""), unit()),
    tile("Block time", flight ? hhmm(flight.block_sec) : "—"),
    tile("Air time", flight ? hhmm(flight.air_sec) : "—"),
    tile("Distance flown", flight ? nf(flight.distance_nm) : "—", "nm"),
    flight && flight.landing ? tile("Touchdown", nf(flight.landing.fpm), "fpm") : tile("Max altitude", flight ? nf(flight.max_alt_ft) : "—", "ft"),
  ].join("") : "";

  const waiting = !simUp && !flight;
  box.innerHTML = `
    <div class="panel-title"><span class="grow">${flight ? "Current flight" : waiting ? "Waiting for X-Plane" : "Ready for departure"}</span>
      ${sim.source === "mock" ? `<span class="chip-tag accent">Simulated</span>` : ""}</div>
    <div class="route-head">
      <div class="route-end"><div class="icao">${esc(origin || "– – – –")}</div><div class="nm">${esc(o ? o.name : briefMatches && brief.origin.name || "Departure")}</div></div>
      <div class="route-line">${progress != null ? `<div class="flown" style="width:${progress * 100}%"></div>
        <div class="plane" style="left:${progress * 100}%">${icon("plane", "")}</div>` : ""}</div>
      <div class="route-end to"><div class="icao">${esc(dest || "– – – –")}</div><div class="nm">${esc(d ? d.name : briefMatches && brief.destination.name || "Arrival")}</div></div>
    </div>
    ${chips.length ? `<div class="flight-meta">${chips.join("")}</div>` : ""}
    ${waiting ? `<p class="empty-note">Start X-Plane 12 (12.1.1 or later). LiveryManager reads the sim's own
        web API on port 8086 — there is no plugin or connector to install, so there is nothing to crash.
        As soon as the aircraft moves, the flight is tracked and logged when you park at the gate.</p>`
      : `<div class="phases">${steps}</div><div class="tiles">${tiles}</div>`}
    <div class="panel-actions">
      <button class="btn primary" data-act="map">${icon("map")}Live map</button>
      ${waiting && state.info && state.info.xplane && state.info.xplane.available && !state.info.xplane.running
        ? `<button class="btn" data-act="launch">${icon("play")}Start X-Plane</button>` : ""}
      <span class="grow"></span>
      ${flight && flight.off_at ? `<button class="btn" data-act="finish" title="End the flight here and write it to the logbook">${icon("book")}Finish &amp; log</button>` : ""}
      ${flight ? `<button class="btn danger" data-act="discard" title="Stop tracking this flight without logging it">Discard</button>` : ""}
    </div>`;
  renderDashAirframe();
}

function airportCached(icao) {
  if (!icao) return null;
  if (!ops.airports.has(icao)) airport(icao);
  return ops.airports.get(icao) || null;
}

function renderDashAirframe() {
  const box = $("#dash-airframe");
  const frame = ops.live && ops.live.airframe;
  const key = frame ? `${frame.id}:${frame.location}:${frame.livery_id}:${frame.stats.flights}` : "none";
  if (box.dataset.key === key) return;            // the photo would flicker on every tick
  box.dataset.key = key;
  box.classList.add("photo-card");
  if (!frame) {
    box.innerHTML = `
      <div class="photo"><div class="silhouette">${icon("plane", "")}</div></div>
      <div class="photo-body">
        <div class="reg" style="font-size:18px">No airframe selected</div>
        <div class="sub">Pick the aircraft you are flying from your fleet. It is chosen for you when a
          SimBrief plan names a registration in the fleet.</div>
        <div class="panel-actions"><button class="btn" data-goto-fleet>${icon("plane")}Choose from fleet</button></div>
      </div>`;
  } else {
    box.innerHTML = `
      <div class="photo">${frame.has_preview && frame.livery_id
        ? `<img src="/api/thumb/${esc(frame.livery_id)}?t=${encodeURIComponent(TOKEN)}" alt="">`
        : `<div class="silhouette">${icon("plane", "")}</div>`}</div>
      <div class="photo-body">
        <div class="kicker">${frame.active ? "Flying" : "Matched from the sim"}</div>
        <div class="reg">${esc(frame.registration)}</div>
        <div class="sub">${esc([frame.type, frame.airline].filter(Boolean).join(" · ") || "—")}</div>
        <div class="flight-meta" style="margin:8px 0 0">
          ${frame.location ? `<span class="chip-tag">${icon("pin", "ic xs")}${esc(frame.location)}</span>` : ""}
          <span class="chip-tag">${icon("clock", "ic xs")}${hours(frame.stats.block_sec)} h</span>
          <span class="chip-tag">${frame.stats.flights} flights</span>
        </div>
        <div class="panel-actions"><button class="btn" data-open-frame="${esc(frame.id)}">${icon("edit")}Details</button>
          <button class="btn ghost" data-goto-fleet>Change</button></div>
      </div>`;
  }
  const goto = box.querySelectorAll("[data-goto-fleet]");
  goto.forEach((b) => { b.onclick = () => showView("fleet"); });
  const open = box.querySelector("[data-open-frame]");
  if (open) open.onclick = () => openAirframe(open.dataset.openFrame);
}

function renderDashPlan() {
  const box = $("#dash-plan");
  const sb = ops.simbrief;
  const brief = sb && sb.briefing;
  if (!sb) { box.innerHTML = ""; return; }
  if (!sb.pilot_id && !brief) {
    box.innerHTML = `<div class="panel-title">${icon("route")}SimBrief</div>
      <p class="empty-note">Add your SimBrief pilot ID and new flight plans load here by themselves.</p>
      <div class="panel-actions"><button class="btn primary" data-goto="settings">Add pilot ID</button></div>`;
  } else if (!brief) {
    box.innerHTML = `<div class="panel-title">${icon("route")}SimBrief</div>
      <p class="empty-note">No plan yet. Generate one on simbrief.com — it appears here within
        ${esc(sb.interval_min)} minutes${sb.auto ? "" : " once automatic checks are on"}.</p>
      ${sb.error ? `<p class="empty-note" style="color:var(--amber)">${esc(sb.error)}</p>` : ""}
      <div class="panel-actions"><button class="btn" data-act="sb-check">${icon("refresh")}Check now</button></div>`;
  } else {
    const fuel = brief.fuel || {};
    const f = brief.units === "lbs" ? 1 / KG_TO_LBS : 1;
    box.innerHTML = `<div class="panel-title">${icon("route")}<span class="grow">Flight plan</span>
        <span class="muted" style="font-size:12px;font-weight:400">${esc(ago(brief.generated))}</span></div>
      <div class="route-head" style="margin-bottom:12px">
        <div class="route-end"><div class="icao" style="font-size:22px">${esc(brief.origin && brief.origin.icao || "")}</div></div>
        <div class="route-line"></div>
        <div class="route-end to"><div class="icao" style="font-size:22px">${esc(brief.destination && brief.destination.icao || "")}</div></div>
      </div>
      <div class="flight-meta" style="margin:0 0 12px">
        ${brief.flightNumber ? `<span class="chip-tag accent"><b>${esc(brief.flightNumber)}</b></span>` : ""}
        ${brief.aircraftType ? `<span class="chip-tag">${esc(brief.aircraftType)}</span>` : ""}
        ${brief.registration ? `<span class="chip-tag">${esc(brief.registration)}</span>` : ""}
      </div>
      <div class="tiles">
        <div class="tile"><div class="k">Distance</div><div class="v">${nf(brief.distanceNm)}<small>nm</small></div></div>
        <div class="tile"><div class="k">Enroute</div><div class="v">${hhmm(brief.eteSec)}</div></div>
        <div class="tile"><div class="k">Block fuel</div><div class="v">${fuel.plan_ramp == null ? "—" : weight(fuel.plan_ramp * f).replace(/ \w+$/, "")}<small>${unit()}</small></div></div>
      </div>
      ${sb.pending ? `<p class="empty-note" style="margin-top:12px;color:var(--accent)">A newer plan (${esc(sb.pending.origin)}–${esc(sb.pending.destination)}) loads when this flight is logged.</p>` : ""}
      <div class="panel-actions"><button class="btn" data-goto="plan">Briefing</button>
        <button class="btn ghost" data-act="sb-check">${icon("refresh")}Check</button></div>`;
  }
  wireGoto(box);
}

function renderDashLogbook() {
  const book = ops.logbook;
  if (!book) return;
  const flights = book.flights;
  const lastLanded = flights.find((f) => f.landing_fpm != null);
  const r = lastLanded ? rating(lastLanded.landing_fpm) : null;
  $("#dash-landing").innerHTML = `<div class="panel-title">${icon("landing")}Last landing</div>
    ${lastLanded ? `<div class="landing-big">${nf(lastLanded.landing_fpm)}<small>fpm</small></div>
      <div class="muted" style="margin-top:8px;font-size:13px">${esc(lastLanded.destination || "")}
        ${lastLanded.landing_g ? ` · ${nf(lastLanded.landing_g, 2)} G` : ""}
        ${lastLanded.bounces ? ` · ${nf(lastLanded.bounces)} bounce${lastLanded.bounces > 1 ? "s" : ""}` : ""}
        · ${esc(day(lastLanded.on_at || lastLanded.out_at))}</div>
      <span class="rating ${r.cls}">${r.label}</span>`
    : `<p class="empty-note">Your touchdown rate shows up here after your first tracked landing.</p>`}`;

  const s = book.stats;
  $("#dash-totals").innerHTML = `<div class="panel-title">${icon("book")}<span class="grow">Logbook</span></div>
    <div class="tiles">
      <div class="tile"><div class="k">Flights</div><div class="v">${nf(s.flights)}</div></div>
      <div class="tile"><div class="k">Hours</div><div class="v">${hours(s.block_sec)}</div></div>
      <div class="tile"><div class="k">Distance</div><div class="v">${nf(s.distance_nm)}<small>nm</small></div></div>
      <div class="tile"><div class="k">Avg landing</div><div class="v">${nf(s.avg_landing_fpm)}<small>fpm</small></div></div>
    </div>
    <div class="panel-actions"><button class="btn" data-goto="logbook">Open logbook</button></div>`;
  wireGoto($("#dash-totals"));

  $("#dash-recent").innerHTML = `<div class="panel-title">Recent flights</div>
    ${flights.length ? flights.slice(0, 5).map(flightRowHTML).join("")
      : `<p class="empty-note">No flights yet. Fly one in X-Plane and it is logged here automatically.</p>`}`;
  wireFlightRows($("#dash-recent"));
}

function wireGoto(root) {
  root.querySelectorAll("[data-goto]").forEach((b) => { b.onclick = () => showView(b.dataset.goto); });
  root.querySelectorAll('[data-act="sb-check"]').forEach((b) => { b.onclick = () => checkSimbrief(b); });
}

/* The flight panel re-renders every second, so its buttons are handled by
   delegation rather than wired one by one. */
function wireDashboard() {
  $("#dash-flight").addEventListener("click", async (e) => {
    const button = e.target.closest("[data-act]");
    if (!button) return;
    const act = button.dataset.act;
    if (act === "map") return showView("live");
    if (act === "launch") return $("#launch-btn").click();
    if (act === "discard" && !confirm("Stop tracking this flight without logging it?")) return;
    if (act === "finish" && !confirm("End the flight here and write it to the logbook?")) return;
    button.disabled = true;
    try {
      const data = await api(`/api/flight/${act}`, { method: "POST", body: {} });
      toast(data.result.message, "good");
    } catch (err) { toast(err.message, "bad"); }
  });
}

async function checkSimbrief(button) {
  if (button) { button.disabled = true; }
  try {
    const data = await api("/api/simbrief/refresh", { method: "POST", body: {} });
    ops.simbrief = data;
    toast(data.result.new ? "SimBrief plan loaded." : "No new plan on SimBrief.", "good");
    await loadFleet();
  } catch (err) {
    toast(err.message, "bad");
    try { await loadSimbrief(); } catch { /* */ }
  }
  if (button) button.disabled = false;
  renderPlanDot();
  refreshVisible();
}

/* ------------------------------------------------------------ plan a flight */

function simbriefDispatchUrl(fields) {
  /* The documented entry is dispatch.php?newflight=1. The field names are
     the ones SimBrief's own API form uses; whether the page pre-fills from
     them is not documented, so the plan is still checked by the pilot. */
  const q = new URLSearchParams({ newflight: "1" });
  for (const [k, v] of Object.entries(fields)) if (v) q.set(k, v);
  return `https://www.simbrief.com/system/dispatch.php?${q}`;
}

function renderPlan() {
  renderPlanNew();
  renderPlanOfp();
}

function renderPlanNew() {
  const box = $("#plan-new");
  const sb = ops.simbrief || {};
  const frames = (ops.fleet && ops.fleet.airframes) || [];
  const active = frames.find((a) => a.active) || null;
  const last = ops.logbook && ops.logbook.flights[0];
  box.innerHTML = `
    <div class="panel-title">${icon("plus")}New flight</div>
    ${!sb.pilot_id ? `<p class="empty-note" style="margin-top:0">Add your SimBrief pilot ID (the number on your
        SimBrief account page) so the plan you generate loads here by itself.</p>
      <div class="form-grid" style="margin-bottom:16px">
        <label class="full">SimBrief pilot ID<input type="text" id="pn-pilot" placeholder="123456" autocomplete="off"></label>
        <button class="btn primary full" id="pn-pilot-save">Save pilot ID</button>
      </div>` : ""}
    <div class="form-grid">
      <label class="full">Airframe
        <select class="select" id="pn-frame" style="width:100%">
          <option value="">— none —</option>
          ${frames.map((a) => `<option value="${esc(a.id)}" ${active && active.id === a.id ? "selected" : ""}>${esc(a.registration)} · ${esc(a.type || "?")}${a.airline ? " · " + esc(a.airline) : ""}</option>`).join("")}
        </select></label>
      <label>From<input type="text" id="pn-from" maxlength="4" placeholder="ICAO" autocomplete="off"></label>
      <label>To<input type="text" id="pn-to" maxlength="4" placeholder="ICAO" autocomplete="off"></label>
      <label>Airline<input type="text" id="pn-airline" maxlength="3" placeholder="DLH" autocomplete="off"></label>
      <label>Flight number<input type="text" id="pn-number" maxlength="5" placeholder="400" autocomplete="off"></label>
      <button class="btn primary full" id="pn-go">${icon("external")}Plan on SimBrief</button>
    </div>
    <p class="empty-note" style="margin:14px 0 0">Generate the flight on SimBrief. ${sb.auto && sb.pilot_id
      ? `It appears here on its own within ${esc(sb.interval_min)} min — or press <b>Check SimBrief now</b>.`
      : "Then press <b>Check SimBrief now</b>."}
      ${sb.checked_at ? `<br>Last checked ${esc(ago(sb.checked_at))}.` : ""}
      ${sb.error ? `<br><span style="color:var(--amber)">${esc(sb.error)}</span>` : ""}</p>`;

  const fill = () => {
    const frame = frames.find((a) => a.id === $("#pn-frame").value);
    $("#pn-from").value = (frame && frame.location) || (last && last.destination) || "";
    $("#pn-airline").value = (frame && frame.airline_icao) || "";
  };
  fill();
  $("#pn-frame").onchange = fill;
  $("#pn-go").onclick = () => {
    const frame = frames.find((a) => a.id === $("#pn-frame").value);
    const fields = {
      orig: $("#pn-from").value.trim().toUpperCase(),
      dest: $("#pn-to").value.trim().toUpperCase(),
      type: frame ? (frame.simbrief_type || frame.type) : "",
      reg: frame ? frame.registration : "",
      airline: $("#pn-airline").value.trim().toUpperCase(),
      fltnum: $("#pn-number").value.trim(),
    };
    if (frame && !frame.active) api(`/api/fleet/${frame.id}/activate`, { method: "POST", body: {} }).then(loadFleet).catch(() => {});
    window.open(simbriefDispatchUrl(fields), "_blank", "noopener");
  };
  const save = $("#pn-pilot-save");
  if (save) save.onclick = async () => {
    try {
      ops.settings = await api("/api/settings", { method: "POST", body: { simbrief_id: $("#pn-pilot").value } });
      await loadSimbrief();
      renderPlan();
      toast("Pilot ID saved.", "good");
    } catch (err) { toast(err.message, "bad"); }
  };
}

function renderPlanOfp() {
  const box = $("#plan-ofp");
  const brief = ops.simbrief && ops.simbrief.briefing;
  if (!brief) {
    box.innerHTML = `<div class="panel"><div class="empty">${icon("route", "")}
      <div class="t">No flight plan loaded</div>
      <div class="s">Your latest SimBrief OFP shows here: route, fuel, weights, weather and the full navlog.</div></div></div>`;
    return;
  }
  const f = brief.units === "lbs" ? 1 / KG_TO_LBS : 1;
  const fuel = brief.fuel || {}, w = brief.weights || {}, t = brief.times || {};
  const wt = (v) => v == null ? "—" : weight(v * f).replace(/ \w+$/, "");
  const tile = (k, v, u = "") => `<div class="tile"><div class="k">${k}</div><div class="v">${v}${u ? `<small>${u}</small>` : ""}</div></div>`;
  const o = brief.origin || {}, d = brief.destination || {}, alt = brief.alternate || {};
  box.innerHTML = `
    <div class="panel">
      <div class="ofp-head">
        <div class="route-head">
          <div class="route-end"><div class="icao">${esc(o.icao || "")}</div><div class="nm">${esc(o.name || "")}${o.rwy ? ` · RWY ${esc(o.rwy)}` : ""}</div></div>
          <div class="route-line"></div>
          <div class="route-end to"><div class="icao">${esc(d.icao || "")}</div><div class="nm">${esc(d.name || "")}${d.rwy ? ` · RWY ${esc(d.rwy)}` : ""}</div></div>
        </div>
      </div>
      <div class="flight-meta" style="margin:16px 0 16px">
        ${brief.flightNumber ? `<span class="chip-tag accent"><b>${esc(brief.flightNumber)}</b></span>` : ""}
        ${brief.callsign ? `<span class="chip-tag">Callsign <b>${esc(brief.callsign)}</b></span>` : ""}
        ${brief.aircraftType ? `<span class="chip-tag">${esc(brief.aircraftType)}${brief.aircraft ? " · " + esc(brief.aircraft) : ""}</span>` : ""}
        ${brief.registration ? `<span class="chip-tag">${esc(brief.registration)}</span>` : ""}
        ${alt.icao ? `<span class="chip-tag">Alternate <b>${esc(alt.icao)}</b></span>` : ""}
        ${brief.airac ? `<span class="chip-tag">AIRAC ${esc(brief.airac)}</span>` : ""}
        <span class="chip-tag">Generated ${esc(ago(brief.generated))}</span>
      </div>
      <div class="tiles">
        ${tile("Distance", nf(brief.distanceNm), "nm")}
        ${tile("Enroute", hhmm(brief.eteSec))}
        ${tile("Cruise", brief.cruiseFt ? "FL" + String(Math.round(brief.cruiseFt / 100)).padStart(3, "0") : "—")}
        ${tile("Cost index", esc(brief.costIndex || "—"))}
        ${tile("Block fuel", wt(fuel.plan_ramp), unit())}
        ${tile("Trip fuel", wt(fuel.enroute_burn), unit())}
        ${tile("Reserve", wt(fuel.reserve), unit())}
        ${tile("Alternate fuel", wt(fuel.alternate_burn), unit())}
        ${tile("ZFW", wt(w.est_zfw), unit())}
        ${tile("TOW", wt(w.est_tow), unit())}
        ${tile("LDW", wt(w.est_ldw), unit())}
        ${tile("Passengers", nf(w.pax_count))}
      </div>
      <div class="panel-actions"><button class="btn primary" data-goto="live">${icon("map")}Show on live map</button></div>
    </div>
    <div class="panel"><div class="panel-title">Schedule</div>
      <div class="tiles">
        ${tile("Out", zulu(t.sched_out))}${tile("Off", zulu(t.sched_off))}
        ${tile("On", zulu(t.sched_on))}${tile("In", zulu(t.sched_in))}
        ${tile("Block", hhmm(t.sched_block))}${tile("Taxi out", hhmm(t.taxi_out))}
      </div>
    </div>
    <div class="panel"><div class="panel-title">Route</div>
      <div class="routestr">${esc(brief.route || "—")}</div>
    </div>
    ${o.metar || d.metar ? `<div class="panel"><div class="panel-title">Weather</div>
      ${o.metar ? `<p class="metar"><b>${esc(o.icao)}</b>${esc(o.metar)}</p>` : ""}
      ${d.metar ? `<p class="metar"><b>${esc(d.icao)}</b>${esc(d.metar)}</p>` : ""}</div>` : ""}
    <div class="panel"><div class="panel-title">Navlog <span class="muted" style="font-weight:400;font-size:12px">${(brief.legs || []).length} fixes</span></div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Fix</th><th>Via</th><th>Altitude</th><th>Wind</th><th>OAT</th><th>Time</th><th>Fuel left</th></tr></thead>
        <tbody>${(brief.legs || []).map((l) => `<tr class="${l.isProc ? "proc" : ""}">
          <td class="id">${esc(l.ident)}</td><td>${esc(l.via || "DCT")}</td>
          <td>${l.altFt == null ? "—" : l.altFt >= 18000 ? "FL" + Math.round(l.altFt / 100) : nf(l.altFt) + " ft"}</td>
          <td>${l.windDir == null ? "—" : `${String(Math.round(l.windDir)).padStart(3, "0")}/${Math.round(l.windSpd || 0)}`}</td>
          <td>${l.oat == null ? "—" : Math.round(l.oat) + "°"}</td>
          <td>${hhmm(l.timeTotalSec)}</td>
          <td>${wt(l.fuelRemaining)}</td></tr>`).join("")}</tbody>
      </table></div>
    </div>`;
  wireGoto(box);
}

/* ---------------------------------------------------------------- leaflet */

let leafletPromise = null;
function loadLeaflet() {
  if (window.L) return Promise.resolve(window.L);
  if (leafletPromise) return leafletPromise;
  leafletPromise = new Promise((resolve, reject) => {
    // Pinned by hash: this page holds the session token, so a changed file
    // on the CDN must fail to load rather than run with it.
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
    css.integrity = "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=";
    css.crossOrigin = "anonymous";
    document.head.append(css);
    const js = document.createElement("script");
    js.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
    js.integrity = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=";
    js.crossOrigin = "anonymous";
    js.onload = () => resolve(window.L);
    js.onerror = () => { leafletPromise = null; reject(new Error("offline")); };
    document.head.append(js);
  });
  return leafletPromise;
}

/* Esri's dark canvas: keyless. CARTO's equivalent now answers every keyless
   request with an "API KEY REQUIRED" tile (see map.js). */
function baseLayer(L) {
  return L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}", {
    maxZoom: 16, minZoom: 2,
    attribution: "Tiles &copy; Esri &mdash; Esri, HERE, Garmin, &copy; OpenStreetMap contributors",
  });
}

/* ---------------------------------------------------------------- logbook */

const logView = { map: null, layer: null, lines: new Map() };

function filteredFlights() {
  const q = ($("#log-search").value || "").trim().toLowerCase();
  let rows = (ops.logbook ? ops.logbook.flights : []).slice();
  if (q) rows = rows.filter((f) => [f.origin, f.destination, f.flight_number, f.callsign, f.registration,
    f.aircraft_type, f.airline, f.acf, f.notes].some((v) => v && String(v).toLowerCase().includes(q)));
  const sort = $("#log-sort").value;
  const when = (f) => f.out_at || f.created_at || 0;
  rows.sort({
    new: (a, b) => when(b) - when(a),
    old: (a, b) => when(a) - when(b),
    long: (a, b) => (b.block_sec || 0) - (a.block_sec || 0),
    landing: (a, b) => Math.abs(a.landing_fpm ?? -9999) - Math.abs(b.landing_fpm ?? -9999),
  }[sort]);
  return rows;
}

function flightRowHTML(f) {
  const what = [hhmm(f.block_sec), f.flight_number || f.registration || f.aircraft_type].filter((v) => v && v !== "—");
  return `<div class="flight-row ${ops.selectedFlight === f.id ? "active" : ""}" data-flight="${esc(f.id)}">
    <span class="tint">${icon("plane", "")}</span>
    <span class="pair">${esc(f.origin || "????")}<span class="arr">→</span>${esc(f.destination || "????")}</span>
    <span class="what">${esc(what.join(" · ") || "—")}</span>
    <span class="fpm ${fpmClass(f.landing_fpm)}">${f.landing_fpm == null ? "" : nf(f.landing_fpm)}</span>
  </div>`;
}

function wireFlightRows(root) {
  root.querySelectorAll("[data-flight]").forEach((row) => {
    row.onclick = () => openFlight(row.dataset.flight);
    row.onmouseenter = () => highlightLine(row.dataset.flight, true);
    row.onmouseleave = () => highlightLine(row.dataset.flight, false);
  });
}

function renderLogbook() {
  if (!ops.logbook) return;
  const rows = filteredFlights();
  const s = ops.logbook.stats;
  $("#log-totals").innerHTML = `
    <div><div class="k">Total Flights</div><div class="v">${nf(s.flights)}</div></div>
    <div><div class="k">Total Hours</div><div class="v">${hours(s.block_sec)}</div></div>
    <div><div class="k">Total Distance</div><div class="v">${nf(s.distance_nm)}nm</div></div>`;
  $("#log-list").innerHTML = rows.length ? rows.map(flightRowHTML).join("")
    : `<div class="empty">${icon("book", "")}<div class="t">${ops.logbook.flights.length ? "No flights match" : "Your logbook is empty"}</div>
       <div class="s">${ops.logbook.flights.length ? "" : "Fly in X-Plane and every flight is logged here when you park — or add one by hand."}</div></div>`;
  wireFlightRows($("#log-list"));
  $("#log-export").href = `/api/logbook.csv?t=${encodeURIComponent(TOKEN)}`;
  drawLogbookMap(rows);
}

async function drawLogbookMap(rows) {
  const fallback = $("#logbook-map-fallback");
  let L;
  try { L = await loadLeaflet(); } catch {
    fallback.textContent = "The map needs an internet connection for its tiles. Your logbook is all here on the right.";
    return;
  }
  fallback.classList.add("hidden");
  if (!logView.map) {
    logView.map = L.map("logbook-map", { worldCopyJump: true, zoomControl: true, attributionControl: true })
      .setView([30, 10], 2);
    baseLayer(L).addTo(logView.map);
    logView.layer = L.layerGroup().addTo(logView.map);
  }
  // The map may have been laid out while its view was hidden.
  setTimeout(() => logView.map.invalidateSize(), 0);
  logView.layer.clearLayers();
  logView.lines.clear();
  const airports = new Map();
  const bounds = [];
  for (const f of rows) {
    const line = flightLine(f);
    if (!line) continue;
    const poly = L.polyline(line, { color: "#cfd6df", weight: 1.4, opacity: .75 }).addTo(logView.layer);
    poly.on("click", () => openFlight(f.id));
    poly.bindTooltip(`${esc(f.origin || "?")} → ${esc(f.destination || "?")}`, { sticky: true, className: "apt-tip" });
    logView.lines.set(f.id, poly);
    bounds.push(...line);
    if (f.origin && f.origin_pos) airports.set(f.origin, f.origin_pos);
    if (f.destination && f.destination_pos) airports.set(f.destination, f.destination_pos);
  }
  for (const [icao, pos] of airports) {
    L.circleMarker(pos, { radius: 3.5, color: "#4ea1f3", weight: 1, fillColor: "#4ea1f3", fillOpacity: .9 })
      .bindTooltip(esc(icao), { className: "apt-tip" }).addTo(logView.layer);
  }
  if (bounds.length) logView.map.fitBounds(L.latLngBounds(bounds).pad(0.15), { maxZoom: 7 });
}

function highlightLine(id, on) {
  const line = logView.lines.get(id);
  if (!line) return;
  line.setStyle(on ? { color: "#4ea1f3", weight: 3, opacity: 1 } : { color: "#cfd6df", weight: 1.4, opacity: .75 });
  if (on) line.bringToFront();
}

function wireLogbook() {
  let timer;
  $("#log-search").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(renderLogbook, 150); });
  $("#log-sort").onchange = renderLogbook;
  $("#log-add").onclick = () => openFlight(null, true);
}

/* ------------------------------------------------------------ flight card */

let flightMap = null;

function openFlight(id, editing = false) {
  const f = id ? (ops.logbook.flights.find((x) => x.id === id)) : {};
  if (id && !f) return;
  ops.selectedFlight = id;
  const card = $("#flight-card");
  if (editing) { renderFlightForm(f); }
  else { renderFlightCard(f); }
  $("#flight-modal").classList.remove("hidden");
  if (!editing) drawFlightMap(f);
  card.querySelectorAll("[data-close]").forEach((b) => { b.onclick = closeFlight; });
}

function closeFlight() {
  $("#flight-modal").classList.add("hidden");
  ops.selectedFlight = null;
}

function renderFlightCard(f) {
  const r = rating(f.landing_fpm);
  const plannedTo = f.planned_destination && f.planned_destination !== f.destination ? f.planned_destination : null;
  const row = (k, v) => v == null || v === "" || v === "—" ? "" : `<dt>${k}</dt><dd>${v}</dd>`;
  $("#flight-card").innerHTML = `
    <header><h2>${icon("plane")}${esc(f.origin || "????")} → ${esc(f.destination || "????")}
      ${f.flight_number ? `<span class="chip-tag accent" style="margin-left:6px"><b>${esc(f.flight_number)}</b></span>` : ""}</h2>
      <button class="btn ghost icon" data-close>${icon("close")}</button></header>
    <div class="modal-body">
      <div class="flight-detail">
        <div>
          <div class="mini-map" id="flight-map"><div class="map-fallback">Loading map…</div></div>
          <div class="tiles" style="margin-top:14px">
            <div class="tile"><div class="k">Block</div><div class="v">${hhmm(f.block_sec)}</div></div>
            <div class="tile"><div class="k">Air</div><div class="v">${hhmm(f.air_sec)}</div></div>
            <div class="tile"><div class="k">Distance</div><div class="v">${nf(f.distance_nm)}<small>nm</small></div></div>
            <div class="tile"><div class="k">Fuel used</div><div class="v">${f.fuel_used_kg == null ? "—" : weight(f.fuel_used_kg).replace(/ \w+$/, "")}<small>${unit()}</small></div></div>
            <div class="tile"><div class="k">Landing</div><div class="v">${nf(f.landing_fpm)}<small>fpm</small></div></div>
          </div>
        </div>
        <div>
          ${r ? `<span class="rating ${r.cls}" style="margin:0 0 14px">${r.label} landing</span>` : ""}
          <dl class="kv">
            ${row("Date", esc(day(f.out_at)))}
            ${row("From", esc([f.origin, f.origin_name].filter(Boolean).join(" · ")))}
            ${row("To", esc([f.destination, f.destination_name].filter(Boolean).join(" · ")))}
            ${plannedTo ? row("Planned to", `${esc(plannedTo)} <span style="color:var(--amber)">diverted</span>`) : ""}
            ${row("Callsign", esc(f.callsign || ""))}
            ${row("Aircraft", esc([f.registration, f.aircraft_type, f.airline].filter(Boolean).join(" · ")))}
            ${row("Sim aircraft", esc(f.acf || ""))}
            ${row("Block off", f.out_at && f.source === "tracked" ? zulu(f.out_at) : "")}
            ${row("Takeoff", zulu(f.off_at) === "—" ? "" : zulu(f.off_at))}
            ${row("Landing", zulu(f.on_at) === "—" ? "" : zulu(f.on_at))}
            ${row("Block on", f.in_at && f.source === "tracked" ? zulu(f.in_at) : "")}
            ${row("Planned distance", f.planned_distance_nm ? nf(f.planned_distance_nm) + " nm" : "")}
            ${row("Planned fuel", f.planned_fuel_kg ? weight(f.planned_fuel_kg) : "")}
            ${row("Touchdown", f.landing_g ? `${nf(f.landing_g, 2)} G${f.bounces ? ` · ${nf(f.bounces)} bounce${f.bounces > 1 ? "s" : ""}` : ""}` : "")}
            ${row("Max altitude", f.max_alt_ft ? nf(f.max_alt_ft) + " ft" : "")}
            ${row("Route", f.route ? `<span class="mono" style="font-size:12px">${esc(f.route)}</span>` : "")}
            ${row("Notes", esc(f.notes || ""))}
            ${row("Source", f.source === "manual" ? "Entered by hand" : "Tracked from X-Plane")}
          </dl>
        </div>
      </div>
    </div>
    <footer><span></span>
      <button class="btn danger" id="fl-delete">${icon("trash")}Delete</button>
      <button class="btn" id="fl-edit">${icon("edit")}Edit</button>
      <button class="btn primary" data-close>Done</button></footer>`;
  $("#fl-edit").onclick = () => { renderFlightForm(f); $("#flight-card").querySelectorAll("[data-close]").forEach((b) => { b.onclick = closeFlight; }); };
  $("#fl-delete").onclick = async () => {
    if (!confirm(`Delete the flight ${f.origin || "?"} → ${f.destination || "?"} from your logbook? This cannot be undone.`)) return;
    try {
      ops.logbook = await api(`/api/logbook/${f.id}/delete`, { method: "POST", body: {} });
      closeFlight();
      await loadFleet();
      refreshVisible();
      toast("Flight deleted.", "good");
    } catch (err) { toast(err.message, "bad"); }
  };
}

const localInput = (ts) => {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
const parseHHMM = (text) => {
  const m = String(text || "").trim().match(/^(\d{1,3})(?::(\d{1,2}))?$/);
  return m ? (Number(m[1]) * 60 + Number(m[2] || 0)) * 60 : null;
};

function renderFlightForm(f) {
  const isNew = !f.id;
  const field = (id, label, value, attrs = "") => `<label>${label}<input type="text" id="${id}" value="${esc(value ?? "")}" autocomplete="off" ${attrs}></label>`;
  $("#flight-card").innerHTML = `
    <header><h2>${icon(isNew ? "plus" : "edit")}${isNew ? "Add a flight" : "Edit flight"}</h2>
      <button class="btn ghost icon" data-close>${icon("close")}</button></header>
    <div class="modal-body">
      <div class="form-grid">
        ${field("ff-from", "From (ICAO)", f.origin, 'maxlength="8"')}
        ${field("ff-to", "To (ICAO)", f.destination, 'maxlength="8"')}
        <label>Block off (local time)<input type="datetime-local" id="ff-out" value="${localInput(f.out_at || (isNew ? Date.now() / 1000 : null))}"></label>
        ${field("ff-block", "Block time (h:mm)", f.block_sec != null ? hhmm(f.block_sec) : "", 'placeholder="2:15"')}
        ${field("ff-air", "Air time (h:mm)", f.air_sec != null ? hhmm(f.air_sec) : "", 'placeholder="1:55"')}
        ${field("ff-dist", "Distance (nm)", f.distance_nm, 'inputmode="decimal"')}
        ${field("ff-number", "Flight number", f.flight_number)}
        ${field("ff-callsign", "Callsign", f.callsign)}
        ${field("ff-reg", "Registration", f.registration)}
        ${field("ff-type", "Type (ICAO)", f.aircraft_type, 'maxlength="6"')}
        ${field("ff-airline", "Airline", f.airline)}
        ${field("ff-fuel", `Fuel used (${unit()})`, fromKg(f.fuel_used_kg), 'inputmode="decimal"')}
        ${field("ff-fpm", "Landing rate (fpm)", f.landing_fpm, 'inputmode="numeric" placeholder="-150"')}
        <label class="full">Notes<textarea id="ff-notes">${esc(f.notes || "")}</textarea></label>
      </div>
    </div>
    <footer><span>${isNew ? "Times and distances you leave empty stay empty." : "The flown track is kept as it was recorded."}</span>
      <button class="btn" data-close>Cancel</button>
      <button class="btn primary" id="ff-save">${isNew ? "Add to logbook" : "Save"}</button></footer>`;
  $("#ff-save").onclick = async () => {
    const out = $("#ff-out").value ? new Date($("#ff-out").value).getTime() / 1000 : null;
    const block = parseHHMM($("#ff-block").value);
    const body = {
      origin: $("#ff-from").value, destination: $("#ff-to").value,
      out_at: out, block_sec: block, air_sec: parseHHMM($("#ff-air").value),
      in_at: out && block ? out + block : (isNew ? null : f.in_at),
      distance_nm: $("#ff-dist").value, flight_number: $("#ff-number").value,
      callsign: $("#ff-callsign").value, registration: $("#ff-reg").value.toUpperCase(),
      aircraft_type: $("#ff-type").value.toUpperCase(), airline: $("#ff-airline").value,
      fuel_used_kg: toKg($("#ff-fuel").value), landing_fpm: $("#ff-fpm").value,
      notes: $("#ff-notes").value,
    };
    if (($("#ff-block").value && block == null) || ($("#ff-air").value && body.air_sec == null)) {
      toast("Times are hours and minutes, like 2:15.", "bad");
      return;
    }
    try {
      const data = await api(isNew ? "/api/logbook" : `/api/logbook/${f.id}/update`, { method: "POST", body });
      ops.logbook = { flights: data.flights, stats: data.stats };
      await loadFleet();
      refreshVisible();
      openFlight(data.flight.id);
      toast(isNew ? "Flight added." : "Saved.", "good");
    } catch (err) { toast(err.message, "bad"); }
  };
}

async function drawFlightMap(f) {
  let L;
  try { L = await loadLeaflet(); } catch {
    $("#flight-map .map-fallback").textContent = "The map needs an internet connection.";
    return;
  }
  if (flightMap) { flightMap.remove(); flightMap = null; }
  const el = $("#flight-map");
  if (!el) return;
  el.innerHTML = "";
  flightMap = L.map(el, { zoomControl: false, attributionControl: true }).setView([30, 10], 2);
  baseLayer(L).addTo(flightMap);
  const line = flightLine(f);
  if (!line) {
    el.insertAdjacentHTML("beforeend", `<div class="map-fallback">No track for this flight.</div>`);
    return;
  }
  L.polyline(line, { color: "#4ea1f3", weight: 3 }).addTo(flightMap);
  const ends = [[line[0], f.origin], [line[line.length - 1], f.destination]];
  for (const [pos, label] of ends) {
    L.circleMarker(pos, { radius: 5, color: "#fff", weight: 2, fillColor: "#4ea1f3", fillOpacity: 1 })
      .bindTooltip(esc(label || ""), { permanent: true, direction: "top", className: "apt-tip" }).addTo(flightMap);
  }
  setTimeout(() => { flightMap.invalidateSize(); flightMap.fitBounds(L.latLngBounds(line).pad(0.25), { maxZoom: 9 }); }, 30);
}

/* ------------------------------------------------------------------ fleet */

function sortedFrames() {
  const q = ($("#fleet-search").value || "").trim().toLowerCase();
  let rows = (ops.fleet ? ops.fleet.airframes : []).slice();
  if (q) rows = rows.filter((a) => [a.registration, a.type, a.airline, a.airline_icao, a.location, a.name, a.livery_name]
    .some((v) => v && String(v).toLowerCase().includes(q)));
  const by = $("#fleet-sort").value;
  rows.sort({
    used: (a, b) => (b.stats.block_sec - a.stats.block_sec) || a.registration.localeCompare(b.registration),
    recent: (a, b) => (b.stats.last_flown || 0) - (a.stats.last_flown || 0),
    reg: (a, b) => a.registration.localeCompare(b.registration),
    type: (a, b) => (a.type || "").localeCompare(b.type || "") || a.registration.localeCompare(b.registration),
    airline: (a, b) => (a.airline || "").localeCompare(b.airline || "") || a.registration.localeCompare(b.registration),
  }[by]);
  return rows;
}

function renderFleet() {
  if (!ops.fleet) return;
  const rows = sortedFrames();
  const total = ops.fleet.airframes.length;
  $("#fleet-sub").textContent = total
    ? `${total} airframe${total > 1 ? "s" : ""}. Click one to edit it, see its hours, or fly it.`
    : "Your airframes, their liveries, and where they are parked.";
  const cards = rows.map((a) => `
    <article class="ac-card ${a.active ? "active" : ""}" data-frame="${esc(a.id)}">
      ${a.has_preview && a.livery_id
        ? `<img loading="lazy" src="/api/thumb/${esc(a.livery_id)}?t=${encodeURIComponent(TOKEN)}" alt="">`
        : `<div class="silhouette">${icon("plane", "")}</div>`}
      <div class="shade"></div>
      <div class="txt">
        <div class="reg">${esc(a.registration)}</div>
        <div class="type">${esc(a.type || "")}</div>
        <div class="airline">${esc(a.airline || a.name || "")}</div>
      </div>
      <div class="foot">
        ${a.active ? `<span class="chip-tag accent">${icon("star", "ic xs")}Flying</span>` : ""}
        ${a.location ? `<span class="chip-tag">${icon("pin", "ic xs")}${esc(a.location)}</span>` : ""}
        ${a.stats.flights ? `<span class="chip-tag">${hours(a.stats.block_sec)} h</span>` : ""}
      </div>
    </article>`).join("");
  $("#fleet-grid").innerHTML = cards + `
    <article class="ac-card add" id="fleet-add-card"><div>${icon("plus", "")}
      <span>${total ? "Add airframe" : "Add your first airframe"}</span>
      <span class="muted" style="font-size:12px">or use “Add to fleet” on any livery</span></div></article>`;
  $$("#fleet-grid [data-frame]").forEach((card) => { card.onclick = () => openAirframe(card.dataset.frame); });
  $("#fleet-add-card").onclick = () => openAirframe(null);
}

function wireFleet() {
  let timer;
  $("#fleet-search").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(renderFleet, 120); });
  $("#fleet-sort").onchange = renderFleet;
  $("#fleet-add").onclick = () => openAirframe(null);
}

async function openAirframeFromLivery(liveryId) {
  try {
    const { airframe } = await api(`/api/fleet/suggest?livery=${liveryId}`);
    if (!ops.fleet) await loadFleet();
    showView("fleet");
    openAirframe(null, airframe);
  } catch (err) { toast(err.message, "bad"); }
}
window.openAirframeFromLivery = openAirframeFromLivery;

function liveryOptions(aircraftId, selected) {
  const ac = state.library && state.library.aircraft.find((a) => a.id === aircraftId);
  if (!ac) return `<option value="">—</option>`;
  return `<option value="">— none —</option>` + ac.liveries.map((lv) =>
    `<option value="${esc(lv.name)}" ${lv.name === selected ? "selected" : ""}>${esc(lv.name)}${lv.enabled ? "" : " (disabled)"}</option>`).join("");
}

function openAirframe(id, preset = null) {
  const existing = id ? ops.fleet.airframes.find((a) => a.id === id) : null;
  if (id && !existing) return;
  const a = existing || { registration: "", type: "", airline: "", airline_icao: "", location: "", simbrief_type: "",
    aircraft_id: "", livery_name: "", notes: "", stats: null, recent: [], ...(preset || {}) };
  const isNew = !existing;
  const aircraft = state.library ? state.library.aircraft.filter((ac) => ac.livery_count || ac.id === a.aircraft_id) : [];
  const v = (x) => esc(x ?? "");
  const photo = (frame) => frame.has_preview && frame.livery_id
    ? `<img src="/api/thumb/${esc(frame.livery_id)}?t=${encodeURIComponent(TOKEN)}" alt="">`
    : `<div class="silhouette">${icon("plane", "")}</div>`;
  const s = a.stats;

  $("#airframe-card").innerHTML = `
    <header><h2>${isNew ? "New airframe" : v(a.registration)}</h2>
      ${!isNew ? `<button class="btn danger icon" id="af-delete" title="Remove from the fleet">${icon("trash")}</button>` : ""}
      <button class="btn ghost icon" data-close style="color:#fff">${icon("close")}</button></header>
    <div class="modal-body">
      <div class="af-top">
        <div class="form-grid">
          <label>Registration<input type="text" id="af-reg" value="${v(a.registration)}" placeholder="D-AIBA" maxlength="12" autocomplete="off"></label>
          <label>Type (ICAO)<input type="text" id="af-type" value="${v(a.type)}" placeholder="A20N" maxlength="4" autocomplete="off"></label>
          <label>Airline<input type="text" id="af-airline" value="${v(a.airline)}" placeholder="Lufthansa" autocomplete="off"></label>
          <label>Airline ICAO<input type="text" id="af-airline-icao" value="${v(a.airline_icao)}" placeholder="DLH" maxlength="3" autocomplete="off"></label>
          <label>Location<input type="text" id="af-location" value="${v(a.location)}" placeholder="EDDF" maxlength="4" autocomplete="off"></label>
          <label>SimBrief airframe<input type="text" id="af-sbtype" value="${v(a.simbrief_type)}" placeholder="same as type" autocomplete="off"></label>
          <label class="full">X-Plane aircraft
            <select class="select" id="af-aircraft" style="width:100%">
              <option value="">— not linked —</option>
              ${aircraft.map((ac) => `<option value="${esc(ac.id)}" ${ac.id === a.aircraft_id ? "selected" : ""}>${esc(ac.name)}</option>`).join("")}
            </select></label>
          <label class="full">Livery
            <select class="select" id="af-livery" style="width:100%">${liveryOptions(a.aircraft_id, a.livery_name)}</select></label>
          <label class="full">Notes<textarea id="af-notes" rows="2">${v(a.notes)}</textarea></label>
        </div>
        <div class="af-side">
          <div class="af-photo" id="af-photo">${photo(a)}</div>
          ${!isNew ? `<button class="btn ${a.active ? "" : "primary"} block" id="af-activate">${icon("star")}${a.active ? "Flying this airframe — stop" : "Fly this airframe"}</button>
            <button class="btn block" id="af-plan">${icon("route")}Plan a flight</button>` : ""}
          <p class="empty-note" style="font-size:12px;margin:0">The airframe being flown is written to the logbook with every
            flight, and is parked at the destination when you arrive.</p>
        </div>
      </div>
      ${s ? `<h3 class="section-title">Airframe Stats</h3>
      <div class="af-stats">
        <div>${icon("clock")}<b>${hours(s.block_sec)}</b> flight hours</div>
        <div>${icon("plane")}<b>${nf(s.flights)}</b> flights logged</div>
        <div>${icon("fuel")}<b>${s.fuel_used_kg ? weight(s.fuel_used_kg) : "—"}</b> burned</div>
        <div>${icon("distance")}<b>${nf(s.distance_nm)}</b> nm travelled</div>
      </div>
      ${a.recent && a.recent.length ? `<h3 class="section-title">Recent flights</h3>${a.recent.map(flightRowHTML).join("")}` : ""}` : ""}
    </div>
    <footer><span>${isNew && preset ? "Filled in from the livery’s name — check the registration." : ""}</span>
      <button class="btn" data-close>Cancel</button>
      <button class="btn primary" id="af-save">${isNew ? "Add to fleet" : "Save"}</button></footer>`;

  const card = $("#airframe-card");
  card.querySelectorAll("[data-close]").forEach((b) => { b.onclick = () => $("#airframe-modal").classList.add("hidden"); });
  card.querySelectorAll("[data-flight]").forEach((row) => {
    row.onclick = async () => {
      $("#airframe-modal").classList.add("hidden");
      if (!ops.logbook) await loadLogbook();
      openFlight(row.dataset.flight);
    };
  });
  $("#af-aircraft").onchange = (e) => { $("#af-livery").innerHTML = liveryOptions(e.target.value, ""); };
  $("#af-livery").onchange = () => {
    const ac = state.library && state.library.aircraft.find((x) => x.id === $("#af-aircraft").value);
    const lv = ac && ac.liveries.find((x) => x.name === $("#af-livery").value);
    $("#af-photo").innerHTML = photo({ has_preview: lv && lv.has_preview, livery_id: lv && lv.id });
    if (lv && !$("#af-type").value && ac.icao) $("#af-type").value = ac.icao.toUpperCase().slice(0, 4);
  };

  $("#af-save").onclick = async () => {
    const body = {
      registration: $("#af-reg").value, type: $("#af-type").value, airline: $("#af-airline").value,
      airline_icao: $("#af-airline-icao").value, location: $("#af-location").value,
      simbrief_type: $("#af-sbtype").value, aircraft_id: $("#af-aircraft").value,
      livery_name: $("#af-livery").value, notes: $("#af-notes").value,
    };
    try {
      const data = await api(isNew ? "/api/fleet" : `/api/fleet/${a.id}/update`, { method: "POST", body });
      ops.fleet = { airframes: data.airframes, active: data.active };
      state.fleetLiveries = new Set(data.airframes.map((x) => x.livery_id).filter(Boolean));
      $("#airframe-modal").classList.add("hidden");
      refreshVisible();
      toast(isNew ? `${data.airframe.registration} added to the fleet.` : "Saved.", "good");
    } catch (err) { toast(err.message, "bad"); }
  };
  const del = $("#af-delete");
  if (del) del.onclick = async () => {
    if (!confirm(`Remove ${a.registration} from your fleet? Its flights stay in the logbook.`)) return;
    try {
      const data = await api(`/api/fleet/${a.id}/delete`, { method: "POST", body: {} });
      ops.fleet = { airframes: data.airframes, active: data.active };
      state.fleetLiveries = new Set(data.airframes.map((x) => x.livery_id).filter(Boolean));
      $("#airframe-modal").classList.add("hidden");
      refreshVisible();
    } catch (err) { toast(err.message, "bad"); }
  };
  const act = $("#af-activate");
  if (act) act.onclick = async () => {
    try {
      const data = await api(`/api/fleet/${a.id}/${a.active ? "deactivate" : "activate"}`, { method: "POST", body: {} });
      ops.fleet = { airframes: data.airframes, active: data.active };
      openAirframe(a.id);
      refreshVisible();
      toast(a.active ? "No airframe selected." : `Flying ${a.registration}.`, "good");
    } catch (err) { toast(err.message, "bad"); }
  };
  const plan = $("#af-plan");
  if (plan) plan.onclick = () => {
    $("#airframe-modal").classList.add("hidden");
    showView("plan");
    const select = $("#pn-frame");
    if (select) { select.value = a.id; select.onchange(); }
  };
  $("#airframe-modal").classList.remove("hidden");
}

/* --------------------------------------------------------------- settings */

async function renderSettings() {
  try { await loadSettings(); } catch (err) { toast(err.message, "bad"); return; }
  const s = ops.settings;
  const sb = ops.simbrief || {};
  const sim = (ops.live && ops.live.sim) || {};
  $("#settings-body").innerHTML = `
    <section class="panel">
      <h2>${icon("route")}SimBrief</h2>
      <p>Your pilot ID is the number on your SimBrief account page. With it, the plan you generate on
        simbrief.com loads here and onto the map by itself. A new plan never replaces the one you are flying —
        it waits until that flight is logged.</p>
      <div class="set-row"><div class="what"><b>Pilot ID</b><span>A number, or your SimBrief username.</span></div>
        <input type="text" id="st-sb-id" value="${esc(s.simbrief_id)}" placeholder="123456" autocomplete="off">
        <button class="btn" id="st-sb-save">Save</button></div>
      <div class="set-row"><div class="what"><b>Load new plans automatically</b>
          <span>${sb.checked_at ? `Last checked ${esc(ago(sb.checked_at))}.` : "Not checked yet."}${sb.error ? ` <span style="color:var(--amber)">${esc(sb.error)}</span>` : ""}</span></div>
        <label class="switch"><input type="checkbox" data-set="simbrief_auto" ${s.simbrief_auto ? "checked" : ""}></label></div>
      <div class="set-row"><div class="what"><b>Check every</b><span>Minutes between checks, 1 to 60.</span></div>
        <input type="number" min="1" max="60" style="width:90px" data-set="simbrief_interval_min" value="${esc(s.simbrief_interval_min)}"></div>
    </section>

    <section class="panel">
      <h2>${icon("book")}Flight tracking</h2>
      <p>Flights are followed from the moment the aircraft moves until it is parked at the gate with the
        parking brake set or the engines off, then written to your logbook.</p>
      <div class="set-row"><div class="what"><b>Log flights automatically</b><span>Turn off to fly without anything being recorded.</span></div>
        <label class="switch"><input type="checkbox" data-set="track_flights" ${s.track_flights ? "checked" : ""}></label></div>
      <div class="set-row"><div class="what"><b>Weights in</b><span>Fuel and weights are stored in kilograms and shown in this unit.</span></div>
        <div class="segment" id="st-unit">
          <button class="chip ${s.weight_unit === "kg" ? "active" : ""}" data-unit="kg">kg</button>
          <button class="chip ${s.weight_unit === "lbs" ? "active" : ""}" data-unit="lbs">lbs</button>
        </div></div>
    </section>

    <section class="panel">
      <h2>${icon("globe")}X-Plane</h2>
      <p>LiveryManager reads the simulator through the web API built into X-Plane 12.1.1 and later — nothing is
        installed into the sim, and the app only ever reads from it.</p>
      <div class="set-row"><div class="what"><b>Installation</b><span class="path">${esc(s.xplane_path || "Not set")}</span></div>
        <button class="btn" id="st-folder">${icon("folder")}Change…</button></div>
      <div class="set-row"><div class="what"><b>Connection</b>
          <span>${sim.source === "mock" ? "Simulated flight (--mock)" : sim.connected ? "Connected to X-Plane" : esc(sim.note || "Waiting for X-Plane")}</span></div>
        <span class="led ${sim.connected ? "" : "off"}"></span></div>
    </section>

    <section class="panel">
      <h2>${icon("download")}Installing liveries</h2>
      <p>Watch the folder your browser downloads into, and install paints from it as they arrive.</p>
      <div class="set-row"><div class="what"><b>Watch the downloads folder</b><span class="path">${esc(s.downloads_dir || "No folder found")}</span></div>
        <label class="switch"><input type="checkbox" id="st-watch" ${s.watch_downloads ? "checked" : ""}></label></div>
      <div class="set-row"><div class="what"><b>Install without asking</b><span>Only when there is no doubt which aircraft a paint is for.</span></div>
        <label class="switch"><input type="checkbox" id="st-auto" ${s.auto_install ? "checked" : ""}></label></div>
    </section>

    <section class="panel">
      <h2>About</h2>
      <p style="margin:0">LiveryManager ${esc(s.version)}. Your logbook, fleet and plans are kept in the app's own
        data folder on this computer; nothing is written into X-Plane except the livery changes you make.</p>
    </section>`;

  const save = async (body, quiet = false) => {
    try {
      ops.settings = await api("/api/settings", { method: "POST", body });
      await loadSimbrief();
      if (!quiet) toast("Saved.", "good");
    } catch (err) { toast(err.message, "bad"); renderSettings(); }
  };
  $$("#settings-body [data-set]").forEach((input) => {
    input.onchange = () => save({ [input.dataset.set]: input.type === "checkbox" ? input.checked : input.value });
  });
  $("#st-sb-save").onclick = async () => { await save({ simbrief_id: $("#st-sb-id").value }); };
  $$("#st-unit [data-unit]").forEach((b) => {
    b.onclick = async () => { await save({ weight_unit: b.dataset.unit }); renderSettings(); };
  });
  $("#st-folder").onclick = () => openSetup();
  const watch = (body) => api("/api/watch", { method: "POST", body }).then(() => toast("Saved.", "good"))
    .catch((err) => toast(err.message, "bad"));
  $("#st-watch").onchange = (e) => watch({ enabled: e.target.checked });
  $("#st-auto").onchange = (e) => watch({ auto_install: e.target.checked });
}

/* ------------------------------------------------------------------ wiring */

window.onView = async (name) => {
  try {
    if (name === "dashboard") {
      if (!ops.logbook) await loadLogbook();
      renderDashboard();
    } else if (name === "plan") {
      if (!ops.fleet) await loadFleet();
      if (!ops.logbook) await loadLogbook();
      renderPlan();
    } else if (name === "logbook") {
      if (!ops.logbook) await loadLogbook();
      renderLogbook();
    } else if (name === "fleet") {
      await loadFleet();
      renderFleet();
    } else if (name === "settings") {
      renderSettings();
    }
  } catch (err) { toast(err.message, "bad"); }
};

window.onAppReady = async () => {
  try {
    await Promise.all([loadSettings(), loadSimbrief(), loadLogbook(), loadFleet()]);
  } catch (err) { toast(err.message, "bad"); }
  startLive();
  if (state.view === "liveries") renderResults();
  window.onView(state.view);
};

$("#sb-refresh").onclick = (e) => checkSimbrief(e.currentTarget);
$("#flight-modal").onclick = (e) => { if (e.target.id === "flight-modal") closeFlight(); };
$("#airframe-modal").onclick = (e) => { if (e.target.id === "airframe-modal") $("#airframe-modal").classList.add("hidden"); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeFlight(); });
wireDashboard();
wireLogbook();
wireFleet();
