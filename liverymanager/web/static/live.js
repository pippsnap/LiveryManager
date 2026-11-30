/* The live map: the flight in progress on a flat chart, SimToolkitPro style.

   The aircraft comes from the same 10 Hz stream the seatback map reads
   (/api/map/stream); the track already flown from the tracker
   (/api/flight/track); the route from the filed plan. Close in, the airport
   is drawn from the sim's own apt.dat - pavement, runways, taxi lines, hold
   short bars and every stand - the same layout the 3D map uses.

   The stream is open only while this view is, so a session spent on the
   logbook costs nothing here. Leaflet itself comes from ops.js (loadLeaflet,
   baseLayer), as do the geometry helpers (nmBetween, greatCircle, unwrap). */

const live = {
  map: null, canvas: null, baseDark: null, baseSat: null, satLabels: null, sat: false,
  stream: null, s: null, lastPan: 0,
  marker: null, flown: null, track: [], tailPts: [], lastTailAt: 0,
  routeKey: null, routeLine: null, routeFixes: null, legs: [], ends: null,
  follow: true, firstFix: false, trackTimer: null, panelTimer: null,
  charts: new Map(),          // icao -> { layer, data, lat, lon } | null while loading
  chartCheckAt: 0,
};

/* Below this zoom an airport is a dot; at and above it, it is drawn in full. */
const CHART_ZOOM = 12;
const MAX_CHARTS = 6;

try {
  live.follow = localStorage.getItem("lm-live-follow") !== "off";
  live.sat = localStorage.getItem("lm-live-sat") === "on";
} catch { /* private mode */ }

/* ------------------------------------------------------------- the chart */

// apt.dat surface codes and painted-line families, coloured as the 3D map
// colours them (map.js) so the two read as one chart.
function surfaceColour(code) {
  if (code === 3 || (code >= 26 && code <= 28)) return "#3c5b36";
  if (code === 4 || code === 29 || code === 30) return "#6b5238";
  if (code === 5 || (code >= 31 && code <= 33)) return "#6d7074";
  if (code === 12 || code === 34 || code === 35) return "#8a7a52";
  if (code === 13) return "#1d4569";
  if (code === 14 || (code >= 36 && code <= 38)) return "#aebfca";
  if (code === 2 || (code >= 23 && code <= 25) || code === 51) return "#787e87";
  return "#4a4f57";
}
const HOLD_LINES = new Set([4, 5, 6, 7, 11, 12, 13, 14, 54, 55, 56, 57, 61, 62, 63, 64]);
const TAXI_LINES = new Set([1, 2, 3, 8, 9, 10, 19, 51, 52, 53, 58, 59, 60]);
function chartLine(t) {
  if (HOLD_LINES.has(t)) return { color: "#e8913f", weight: 2.2 };
  if (TAXI_LINES.has(t)) return { color: "#d4ad35", weight: 1.4 };
  if (t >= 20 && t <= 25) return { color: "#c9d2de", weight: 1.4 };
  if (t >= 30 && t <= 32) return { color: "#c4483c", weight: 1.4 };
  return null;
}
const STAND_COLOURS = { gate: "#7cc0ea", hangar: "#9dabc0", misc: "#7b8799", tie_down: "#7b8799" };

/* "Gate A09" and "Stand 101" say the same thing twice on a chart where every
   dot is a stand; the designator alone is what a pilot reads. */
const standLabel = (name) => String(name || "").replace(/^(gate|stand|parking|ramp|apron)\s+/i, "");

/* apt.dat geometry arrives as flat [lon, lat, lon, lat, ...] arrays. */
function latlngs(flat) {
  const out = [];
  for (let i = 0; i + 1 < flat.length; i += 2) out.push([flat[i + 1], flat[i]]);
  return out;
}

function drawChart(L, data) {
  const layer = L.layerGroup();
  const r = live.canvas;
  for (const pave of data.pavements || []) {
    const rings = pave.rings.map(latlngs).filter((ring) => ring.length > 2);
    if (rings.length) L.polygon(rings, { renderer: r, stroke: false, fillColor: surfaceColour(pave.surface), fillOpacity: 0.9, interactive: false }).addTo(layer);
  }
  for (const pad of data.helipads || []) {
    L.polygon(latlngs(pad.poly), { renderer: r, color: "#c9d2de", weight: 1, fillColor: "#3a3f46", fillOpacity: 1, interactive: false }).addTo(layer);
  }
  for (const rw of data.runways || []) {
    L.polygon(latlngs(rw.poly), { renderer: r, color: "#dfe3e8", weight: 1, fillColor: rw.surface === 13 ? "#1d4569" : "#2f3339", fillOpacity: 1, interactive: false }).addTo(layer);
    const [a, b] = rw.ends;
    L.polyline([[a.lat, a.lon], [b.lat, b.lon]], { renderer: r, color: "#ffffff", weight: 1, opacity: 0.75, dashArray: "10 9", interactive: false }).addTo(layer);
    for (const end of rw.ends) {
      if (!end.name) continue;
      L.marker([end.lat, end.lon], {
        interactive: false, keyboard: false,
        icon: L.divIcon({ className: "rwy-label", html: esc(end.name), iconSize: null }),
      }).addTo(layer);
    }
  }
  for (const line of data.lines || []) {
    const style = chartLine(line.t);
    if (style) L.polyline(latlngs(line.c), { renderer: r, ...style, opacity: 0.95, interactive: false }).addTo(layer);
  }
  for (const stand of data.starts || []) {
    L.circleMarker([stand.lat, stand.lon], {
      renderer: r, radius: 3.2, weight: 1, color: "#0c0d0f",
      fillColor: STAND_COLOURS[stand.kind] || STAND_COLOURS.misc, fillOpacity: 1,
    }).bindTooltip(esc(standLabel(stand.name)), { permanent: true, direction: "right", offset: [4, 0], className: "stand-label" })
      .addTo(layer);
  }
  if (data.tower) {
    L.circleMarker([data.tower.lat, data.tower.lon], { renderer: r, radius: 4, color: "#e07ff5", weight: 2, fillOpacity: 0 })
      .bindTooltip("TWR", { className: "apt-tip" }).addTo(layer);
  }
  return layer;
}

async function ensureChart(L, icao) {
  if (!icao || live.charts.has(icao)) return;
  live.charts.set(icao, null);                     // loading: ask once
  let data = null;
  try { data = await api(`/api/map/layout?icao=${encodeURIComponent(icao)}`); } catch { /* no layout */ }
  if (!data || !live.map) { live.charts.delete(icao); return; }
  // A big airport is a megabyte of geometry: keep only the last few.
  while (live.charts.size > MAX_CHARTS) {
    const [oldest, entry] = live.charts.entries().next().value;
    if (entry && entry.layer) entry.layer.remove();
    live.charts.delete(oldest);
  }
  live.charts.set(icao, { layer: drawChart(L, data), data, lat: data.lat, lon: data.lon });
  syncCharts();
}

/* Show the charts worth showing at this zoom, and ask for the ones missing. */
async function syncCharts(force = false) {
  const L = window.L, map = live.map;
  if (!L || !map) return;
  const zoom = map.getZoom();
  const el = map.getContainer();
  el.classList.toggle("z-fix", zoom >= 7);
  el.classList.toggle("z-rwy", zoom >= 13);
  el.classList.toggle("z-stand", zoom >= 17);
  const near = zoom >= CHART_ZOOM;
  for (const entry of live.charts.values()) {
    if (!entry || !entry.layer) continue;
    if (near && !map.hasLayer(entry.layer)) entry.layer.addTo(map);
    if (!near && map.hasLayer(entry.layer)) entry.layer.remove();
  }
  if (!near) return;
  const now = Date.now();
  if (!force && now - live.chartCheckAt < 1500) return;
  live.chartCheckAt = now;
  const wanted = new Set();
  const here = ops.live && ops.live.here;
  if (here) wanted.add(here.icao);
  const route = (live.s && live.s.route) || {};
  [route.origin, route.dest].forEach((code) => code && wanted.add(code));
  // ...and whatever field the user has scrolled to.
  const c = map.getCenter();
  try {
    const at = await api(`/api/map/near?lat=${c.lat.toFixed(5)}&lon=${c.lng.toFixed(5)}`);
    if (at && at.icao) wanted.add(at.icao);
  } catch { /* open country */ }
  for (const icao of wanted) ensureChart(L, icao);
}

/* --------------------------------------------------------------- aircraft */

const PLANE_SVG = `<svg viewBox="0 0 24 24" width="30" height="30"><path d="M10.2 9 3 6.4V4.6l9.3 1.9 4-3.4a1.6 1.6 0 0 1 2.3 2.3l-3.4 4 1.9 9.3h-1.8L12.7 12l-3 1.5-.4 3.2-1.4.6-1-3.4-3.4-1 .6-1.4 3.2-.4z"/></svg>`;

function aircraftIcon(L) {
  return L.divIcon({ className: "ac-marker", html: `<div class="ac-rot">${PLANE_SVG}</div>`, iconSize: [30, 30], iconAnchor: [15, 15] });
}

function onState(s) {
  live.s = s;
  const L = window.L;
  if (!L || !live.map || s.lat == null) return;
  const ll = [s.lat, s.lon];
  if (!live.marker) live.marker = L.marker(ll, { icon: aircraftIcon(L), interactive: false, zIndexOffset: 1000 }).addTo(live.map);
  else live.marker.setLatLng(ll);
  // The sprite's nose points north-east, so it is turned 45 degrees less.
  const rot = live.marker.getElement() && live.marker.getElement().querySelector(".ac-rot");
  if (rot) rot.style.transform = `rotate(${(s.track || 0) - 45}deg)`;

  if (!live.firstFix) {
    live.firstFix = true;
    // On the ground, open on the airport itself, as a ground chart.
    live.map.setView(ll, s.onGround ? 16 : 8, { animate: false });
    syncCharts(true);
  } else if (live.follow) {
    const now = performance.now();
    if (now - live.lastPan > 250) {
      live.lastPan = now;
      live.map.panTo(ll, { animate: true, duration: 0.25, easeLinearity: 1, noMoveStart: true });
    }
  }

  const now = Date.now();
  if (now - live.lastTailAt > 3000 && !s.paused) {
    live.lastTailAt = now;
    live.tailPts.push(ll);
    if (live.tailPts.length > 2000) live.tailPts = live.tailPts.slice(-2000);
    drawFlown();
  }

  const key = `${s.route?.origin ?? ""}>${s.route?.dest ?? ""}@${s.route?.plan ?? ""}`;
  if (key !== live.routeKey) { live.routeKey = key; loadRoute(s.route || {}); }
}

function drawFlown() {
  const L = window.L;
  if (!L || !live.map) return;
  const pts = unwrap([...live.track.map((p) => [p[0], p[1]]), ...live.tailPts]);
  if (!live.flown) live.flown = L.polyline(pts, { color: "#4ea1f3", weight: 3, opacity: 0.95, interactive: false }).addTo(live.map);
  else live.flown.setLatLngs(pts);
}

async function loadTrack() {
  try {
    const { track } = await api("/api/flight/track");
    live.track = track || [];
    // The tracker's points now cover what the live tail had drawn.
    if (live.track.length) live.tailPts = live.tailPts.slice(-2);
    drawFlown();
  } catch { /* no flight in progress */ }
}

/* ------------------------------------------------------------------ route */

async function loadRoute(route) {
  const L = window.L;
  if (!L || !live.map) return;
  if (live.routeLine) { live.routeLine.remove(); live.routeLine = null; }
  if (live.routeFixes) { live.routeFixes.remove(); live.routeFixes = null; }
  if (live.ends) { live.ends.remove(); live.ends = null; }
  live.legs = [];
  if (route.plan) {
    try {
      const plan = await api(`/api/map/plan?name=${encodeURIComponent(route.plan)}`);
      live.legs = (plan.legs || []).filter((l) => l.lat != null && l.lon != null);
    } catch { /* the plan file went away */ }
  }
  let line = live.legs.map((l) => [l.lat, l.lon]);
  if (line.length < 2 && route.origin && route.dest) {
    const [o, d] = await Promise.all([airport(route.origin), airport(route.dest)]);
    if (o && d) line = greatCircle([o.lat, o.lon], [d.lat, d.lon]);
  }
  if (line.length < 2) return;
  live.routeLine = L.polyline(unwrap(line), { color: "#e07ff5", weight: 2, opacity: 0.85, dashArray: "6 6", interactive: false })
    .addTo(live.map);
  live.routeFixes = L.layerGroup().addTo(live.map);
  live.legs.slice(1, -1).forEach((leg) => {
    L.circleMarker([leg.lat, leg.lon], { radius: 2.5, color: "#e07ff5", weight: 1, fillColor: "#121417", fillOpacity: 1 })
      .bindTooltip(esc(leg.ident), { permanent: true, direction: "right", offset: [3, 0], className: "fix-label" })
      .addTo(live.routeFixes);
  });
  live.ends = L.layerGroup().addTo(live.map);
  for (const code of [route.origin, route.dest]) {
    const a = code && await airport(code);
    if (a) {
      L.circleMarker([a.lat, a.lon], { radius: 5, color: "#fff", weight: 2, fillColor: "#4ea1f3", fillOpacity: 1 })
        .bindTooltip(esc(code), { permanent: true, direction: "top", className: "apt-tip" }).addTo(live.ends);
    }
  }
  if (live.flown) live.flown.bringToFront();
}

/* Distance still to fly: along the filed route from the leg ahead, else direct. */
function progress(s) {
  if (s.lat == null) return null;
  const pos = [s.lat, s.lon];
  const legs = live.legs;
  if (legs.length >= 2) {
    // The leg being flown is the segment the aircraft is closest to - not the
    // nearest fix, which near a cluster of fixes (an airport and its first
    // VOR) is as often behind as ahead. Measured on a flat projection around
    // the aircraft: good enough to pick a segment, not to navigate by.
    const k = Math.cos(pos[0] * Math.PI / 180);
    const xy = (l) => [(l.lon - pos[1]) * 60 * k, (l.lat - pos[0]) * 60];
    let seg = 0, segD = Infinity;
    for (let i = 0; i + 1 < legs.length; i++) {
      const [ax, ay] = xy(legs[i]), [bx, by] = xy(legs[i + 1]);
      const dx = bx - ax, dy = by - ay, len2 = dx * dx + dy * dy;
      const t = len2 ? Math.max(0, Math.min(1, -(ax * dx + ay * dy) / len2)) : 0;
      const d = Math.hypot(ax + t * dx, ay + t * dy);
      if (d < segD) { segD = d; seg = i; }
    }
    const next = seg + 1;
    const leg = (i) => nmBetween([legs[i].lat, legs[i].lon], [legs[i + 1].lat, legs[i + 1].lon]);
    let togo = nmBetween(pos, [legs[next].lat, legs[next].lon]);
    for (let i = next; i + 1 < legs.length; i++) togo += leg(i);
    let total = 0;
    for (let i = 0; i + 1 < legs.length; i++) total += leg(i);
    return { togo, total: Math.max(total, togo), next: legs[next].ident };
  }
  const route = s.route || {};
  const o = airportCached(route.origin), d = airportCached(route.dest);
  if (!d) return null;
  const togo = nmBetween(pos, [d.lat, d.lon]);
  const total = o ? nmBetween([o.lat, o.lon], [d.lat, d.lon]) : null;
  return { togo, total, next: null };
}

/* ------------------------------------------------------------------ panel */

function renderLivePanel() {
  const box = $("#live-panel");
  const s = live.s || {};
  const lv = ops.live || {};
  const tracker = lv.tracker || {};
  const flight = tracker.flight;
  const route = s.route || {};
  const here = lv.here;
  const up = s.connected && !s.stale;
  const p = progress(s);
  const frac = p && p.total ? Math.max(0, Math.min(1, 1 - p.togo / p.total)) : null;
  const eteH = p && s.gsKt > 50 && !s.onGround ? p.togo / s.gsKt : null;
  const eta = eteH != null && s.zuluSec != null ? (s.zuluSec + eteH * 3600) % 86400 : null;
  const clock = (sec) => sec == null ? "—" : `${String(Math.floor(sec / 3600)).padStart(2, "0")}:${String(Math.floor(sec % 3600 / 60)).padStart(2, "0")}Z`;
  const brief = ops.simbrief && ops.simbrief.briefing;
  const number = brief && brief.origin && brief.origin.icao === route.origin ? brief.flightNumber : null;
  const from = route.origin || (flight && flight.origin && flight.origin.icao) || (here && here.icao);
  const tile = (k, v, u = "") => `<div class="tile"><div class="k">${k}</div><div class="v">${v}${u ? `<small>${u}</small>` : ""}</div></div>`;

  box.innerHTML = `
    <div class="lp-route">
      <span>${esc(from || "– – – –")}</span>${icon("plane", "ic sm")}<span>${esc(route.dest || "– – – –")}</span>
      ${number ? `<span class="chip-tag accent"><b>${esc(number)}</b></span>` : ""}
    </div>
    <div class="lp-sub">${esc([s.model || s.acf, s.tail].filter(Boolean).join(" · ") || (up ? "" : "Waiting for X-Plane"))}</div>
    ${frac != null ? `<div class="lp-bar"><i style="width:${(frac * 100).toFixed(1)}%"></i></div>
      <div class="lp-dist"><span>${nf(p.total - p.togo)} nm flown</span><span>${nf(p.togo)} nm to go</span></div>` : ""}
    <div class="tiles lp-tiles">
      ${tile("Phase", esc(PHASE_LABEL[tracker.phase] || "—"))}
      ${tile("Altitude", up ? nf(s.altFt) : "—", "ft")}
      ${tile("Ground speed", up ? nf(s.gsKt) : "—", "kt")}
      ${tile("Vertical", up ? nf(s.vsFpm) : "—", "fpm")}
      ${tile("Heading", up ? String(Math.round(s.hdgTrue || 0) % 360).padStart(3, "0") + "°" : "—")}
      ${tile("Fuel", up && s.fuelKg != null ? weight(s.fuelKg).replace(/ \w+$/, "") : "—", unit())}
      ${tile("Time to go", eteH != null ? hhmm(eteH * 3600) : "—")}
      ${tile("Arriving", eta != null ? clock(eta) : "—")}
    </div>
    ${p && p.next ? `<div class="lp-next">Next fix <b>${esc(p.next)}</b></div>` : ""}
    ${here && s.onGround ? `<div class="lp-next">At <b>${esc(here.icao)}</b> ${esc(here.name || "")}</div>` : ""}`;
}

/* ------------------------------------------------------------- lifecycle */

async function liveEnter() {
  let L;
  try { L = await loadLeaflet(); } catch {
    $("#live-fallback").textContent = "The live map needs an internet connection for its tiles. The Infotainment view and the dashboard still work.";
    return;
  }
  $("#live-fallback").classList.add("hidden");
  if (!live.map) {
    live.map = L.map("live-map", { worldCopyJump: true, zoomControl: true, minZoom: 2, maxZoom: 19 }).setView([30, 10], 3);
    live.canvas = L.canvas({ padding: 0.5 });
    live.baseDark = baseLayer(L);
    live.baseDark.options.maxNativeZoom = 16;
    live.baseDark.options.maxZoom = 19;
    live.baseSat = L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
      maxNativeZoom: 19, maxZoom: 19, attribution: "Imagery &copy; Esri, Maxar, Earthstar Geographics",
    });
    // Place names over the imagery, but under the airport chart and route.
    const labels = live.map.createPane("labels");
    labels.style.zIndex = 350;
    labels.style.pointerEvents = "none";
    live.satLabels = L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", {
      maxNativeZoom: 16, maxZoom: 19, pane: "labels", opacity: 0.85,
    });
    setBase();
    live.map.on("zoomend moveend", () => syncCharts());
    live.map.on("dragstart", () => setFollow(false));
    wireLiveTools();
  }
  setTimeout(() => live.map.invalidateSize(), 0);
  if (!live.stream) {
    live.stream = new EventSource(`/api/map/stream?t=${encodeURIComponent(TOKEN)}`);
    live.stream.onmessage = (ev) => { try { onState(JSON.parse(ev.data)); } catch { /* a torn frame */ } };
  }
  loadTrack();
  clearInterval(live.trackTimer);
  live.trackTimer = setInterval(loadTrack, 30000);
  clearInterval(live.panelTimer);
  live.panelTimer = setInterval(renderLivePanel, 1000);
  renderLivePanel();
  syncCharts(true);
}

function liveLeave() {
  if (live.stream) { live.stream.close(); live.stream = null; }
  clearInterval(live.trackTimer);
  clearInterval(live.panelTimer);
}

function setBase() {
  const map = live.map;
  [live.baseDark, live.baseSat, live.satLabels].forEach((layer) => { if (map.hasLayer(layer)) layer.remove(); });
  if (live.sat) { live.baseSat.addTo(map); live.satLabels.addTo(map); }
  else live.baseDark.addTo(map);
  // Tiles sit under everything drawn on top.
  [live.baseDark, live.baseSat].forEach((layer) => layer.bringToBack && layer.bringToBack());
  $("#live-base span").textContent = live.sat ? "Map" : "Satellite";
}

function setFollow(on) {
  live.follow = on;
  $("#live-follow").classList.toggle("primary", on);
  try { localStorage.setItem("lm-live-follow", on ? "on" : "off"); } catch { /* */ }
  if (on && live.s && live.s.lat != null) live.map.panTo([live.s.lat, live.s.lon]);
}

function wireLiveTools() {
  setFollow(live.follow);
  $("#live-follow").onclick = () => setFollow(!live.follow);
  $("#live-base").onclick = () => {
    live.sat = !live.sat;
    try { localStorage.setItem("lm-live-sat", live.sat ? "on" : "off"); } catch { /* */ }
    setBase();
  };
  $("#live-route").onclick = () => {
    const layers = [live.routeLine, live.flown].filter(Boolean);
    if (!layers.length) return toast("No route or track to show yet.");
    setFollow(false);
    const bounds = window.L.featureGroup(layers).getBounds();
    if (live.marker) bounds.extend(live.marker.getLatLng());
    live.map.fitBounds(bounds.pad(0.15), { maxZoom: 10 });
  };
  $("#live-airport").onclick = async () => {
    const s = live.s || {};
    const route = s.route || {};
    const here = ops.live && ops.live.here;
    const code = (here && s.onGround && here.icao) || (s.onGround ? route.origin : route.dest) || route.origin;
    const a = here && here.icao === code ? here : await airport(code);
    if (!a) return toast("No airport to show yet.");
    setFollow(false);
    live.map.setView([a.lat, a.lon], 15);
    ensureChart(window.L, a.icao);
  };
}

/* Chain onto ops.js's view hook: the stream runs only while this view is open. */
const opsOnView = window.onView;
window.onView = async (name) => {
  if (opsOnView) await opsOnView(name);
  if (name === "live") liveEnter(); else liveLeave();
};
