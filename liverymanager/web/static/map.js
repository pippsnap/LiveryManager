/* The moving map, served inside LiveryManager.
 *
 * The server pushes state at 10 Hz. Nothing is drawn straight from those
 * packets: the page dead-reckons position forward from the last packet using
 * track and ground speed, then eases the rendered state toward that target
 * every frame. That is why it looks smooth on a trickle of data - the same
 * trick the real seatback maps use on a slow GPS feed.
 *
 * This page runs in a frame of its own inside the app, so it keeps its own
 * globals and its own stylesheet. Its endpoints live under /api/map and carry
 * the same per-run session token as every other call in the app.
 */



// Every request the map makes goes through here, so the token is never
// forgotten: without it the server answers 403 and the map stays blank.
const TOKEN = new URLSearchParams(location.search).get('t') || '';
function api(path, params) {
  const query = new URLSearchParams(params || {});
  if (TOKEN) query.set('t', TOKEN);
  const qs = query.toString();
  return `/api/map${path}${qs ? '?' + qs : ''}`;
}

const R_EARTH = 6371008.8;
const rad = Math.PI / 180, deg = 180 / Math.PI;
const $ = (id) => document.getElementById(id);
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const lerp = (a, b, t) => a + (b - a) * t;
const lerpAngle = (a, b, t) => a + (((((b - a) % 360) + 540) % 360) - 180) * t;

// ─────────────────────────────────────────────────────────── cesium setup ──

Cesium.Ion.defaultAccessToken = undefined;

const params = new URLSearchParams(location.search);
const ionToken = params.get('ion');

// Basemaps. Every one of these serves tiles without an account or key, so the
// provider is a swap of a URL template rather than a signup: pick one with
// ?map=<key>, or cycle them in flight with M. Satellite is the default — it is
// what the forward and tail views want; the vector maps are lighter to fetch
// and read better as maps. `retina` sources take a {scale} tag.
//
// CARTO's basemaps used to fill the first three slots. Checked in November
// 2026, they answer every keyless request with an "API KEY REQUIRED" tile, so the same
// three styles now come from Esri's keyless services. The keys are kept so a
// choice saved in localStorage still resolves.
const BASEMAPS = {
  dark:    { labelled: true, label: 'Dark map', maximumLevel: 16,
             url: 'https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}',
             credit: '© Esri, HERE, Garmin, © OpenStreetMap contributors' },
  light:   { labelled: true, label: 'Light map', maximumLevel: 16,
             url: 'https://services.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}',
             credit: '© Esri, HERE, Garmin, © OpenStreetMap contributors' },
  voyager: { labelled: true, label: 'Street map', maximumLevel: 19,
             url: 'https://services.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
             credit: '© Esri, HERE, Garmin, © OpenStreetMap contributors' },
  osm:     { labelled: true, label: 'OpenStreetMap', maximumLevel: 19,
             url: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png',
             credit: '© OpenStreetMap contributors' },
  topo:    { labelled: true, label: 'Topographic', maximumLevel: 17,
             url: 'https://tile.opentopomap.org/{z}/{x}/{y}.png',
             credit: '© OpenStreetMap contributors, SRTM · © OpenTopoMap (CC-BY-SA)' },
  // ArcGIS tiles are addressed row-then-column, hence {z}/{y}/{x}.
  sat:     { label: 'Satellite', maximumLevel: 19,
             url: 'https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
             credit: 'Imagery © Esri, Maxar, Earthstar Geographics' },
  s2:      { label: 'Sentinel-2', maximumLevel: 15,
             url: 'https://tiles.maps.eox.at/wmts/1.0.0/s2cloudless-2020_3857/default/g/{z}/{y}/{x}.jpg',
             credit: 'Sentinel-2 cloudless 2020 by EOX IT Services GmbH (CC BY-NC-SA 4.0)' },
};

// Borders and place names, as a transparent layer over whatever is underneath.
// The vector basemaps already carry their own labels; this is for the satellite
// ones, where a coastline is all you get. Esri draws it to sit on imagery —
// haloed white text — so it stays readable over both sea and desert.
const LABELS = {
  label: 'Borders & places', maximumLevel: 16,
  url: 'https://services.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}',
  credit: '© Esri',
};

function basemapProvider(key) {
  const m = BASEMAPS[key];
  return new Cesium.UrlTemplateImageryProvider({
    url: m.url,
    maximumLevel: m.maximumLevel,
    customTags: m.retina ? { scale: () => (window.devicePixelRatio > 1.5 ? '@2x' : '') } : undefined,
    credit: new Cesium.Credit(m.credit, false),
  });
}

const DEFAULT_MAP = 'sat';
let mapKey = params.get('map') || localStorage.getItem('ife-map') || DEFAULT_MAP;
if (!BASEMAPS[mapKey]) mapKey = DEFAULT_MAP;

// Once you have said yes or no to labels that sticks across basemaps; until
// then each basemap decides for itself, which means on over satellite and off
// over the vector maps that already have them.
let labelPref = params.get('labels') || localStorage.getItem('ife-labels') || null;
const labelsWanted = () => (labelPref ? labelPref === 'on' : !BASEMAPS[mapKey].labelled);
let labelLayer = null;

const viewer = new Cesium.Viewer('globe', {
  baseLayer: new Cesium.ImageryLayer(basemapProvider(mapKey)),
  baseLayerPicker: false, geocoder: false, homeButton: false, sceneModePicker: false,
  navigationHelpButton: false, animation: false, timeline: false, fullscreenButton: false,
  infoBox: false, selectionIndicator: false, requestRenderMode: false,
  contextOptions: { webgl: { alpha: false } },
});

const scene = viewer.scene;
// The aircraft-attached views drive the camera every frame, so input stays off
// in those — a drag would only fight the frame loop. The World view hands the
// camera over once it has finished flying out (see `freeCam` below).
const camCtrl = scene.screenSpaceCameraController;
camCtrl.enableInputs = false;
camCtrl.minimumZoomDistance = 5;            // NOSE sits ~26 m out; don't shove it away
camCtrl.maximumZoomDistance = 6e7;          // ...or lose the globe entirely
scene.globe.showGroundAtmosphere = true;
scene.globe.enableLighting = true;
scene.globe.baseColor = Cesium.Color.fromCssColorString('#0a1018');
scene.highDynamicRange = false;
scene.fog.enabled = true;
scene.fog.density = 0.00012;
try {
  scene.globe.dynamicAtmosphereLighting = true;
  scene.globe.lambertDiffuseMultiplier = 1.5;   // keeps the night side readable
  scene.skyAtmosphere.brightnessShift = 0.15;
} catch { /* older cesium — cosmetic only */ }
viewer.clock.shouldAnimate = false;

// Swap the basemap under everything else; the ion imagery layer, if there is
// one, stays on top of it.
function setBasemap(key) {
  if (!BASEMAPS[key] || key === mapKey) return;
  mapKey = key;
  try { localStorage.setItem('ife-map', key); } catch { /* private mode */ }
  const layers = viewer.imageryLayers;
  const old = layers.get(0);
  layers.addImageryProvider(basemapProvider(key), 0);
  layers.remove(old, true);
  applyLabels();
  showHint(BASEMAPS[key].label + (labelsWanted() ? ' · borders & places' : ''));
}

function applyLabels() {
  const on = labelsWanted();
  if (on === !!labelLayer) return;
  if (on) {
    labelLayer = viewer.imageryLayers.addImageryProvider(new Cesium.UrlTemplateImageryProvider({
      url: LABELS.url,
      maximumLevel: LABELS.maximumLevel,
      credit: new Cesium.Credit(LABELS.credit, false),
    }));
  } else {
    viewer.imageryLayers.remove(labelLayer, true);
    labelLayer = null;
  }
}

applyLabels();

// ── terrain ───────────────────────────────────────────────────────────────
//
// Esri's global elevation service serves quantized-mesh without an account or
// a key, and Cesium reads it natively, so the mountains are there by default:
// the forward, tail and wing views look out over real ground, and an aircraft
// on a stand sits on the field instead of hovering over a smooth ellipsoid.
// A Cesium ion token still wins where one is supplied - its terrain is finer
// and it brings its own imagery.
//
// The airport diagrams need no say in this: they are classification
// primitives, so they drape onto whatever surface is underneath.
const ARCGIS_TERRAIN =
  'https://elevation3d.arcgis.com/arcgis/rest/services/WorldElevation3D/Terrain3D/ImageServer';

const flatTerrain = new Cesium.EllipsoidTerrainProvider();
let terrainWanted = (params.get('terrain') || localStorage.getItem('ife-terrain') || 'on') !== 'off';
let terrain = null;                 // the real provider, once it has loaded

function applyTerrain() {
  scene.terrainProvider = (terrainWanted && terrain) ? terrain : flatTerrain;
  // Every height on the globe just changed; the next pin pass re-probes.
  for (const chart of charts.values()) chart.probeH = [NaN, NaN, NaN];
  endHeights.clear();
  wpCursor = 0;
  tilesMoved = true;
}

(ionToken
  ? (Cesium.Ion.defaultAccessToken = ionToken,
     Cesium.createWorldTerrainAsync({ requestVertexNormals: true }))
  : Cesium.ArcGISTiledElevationTerrainProvider.fromUrl(ARCGIS_TERRAIN)
).then((provider) => { terrain = provider; applyTerrain(); })
 .catch(() => showHint('Terrain is unavailable; the globe stays smooth.'));

if (ionToken) {
  Cesium.IonImageryProvider.fromAssetId(2)
    .then((p) => {
      viewer.imageryLayers.addImageryProvider(p);
      if (labelLayer) viewer.imageryLayers.raiseToTop(labelLayer);   // ion imagery lands late
    })
    .catch(() => console.warn('imagery unavailable for this token'));
}

// Terrain is on, so `fromDegrees` with no height puts a marker on the
// ellipsoid - hundreds of metres under the field at any airport above sea
// level, and it drifts against the terrain-draped chart as the camera moves.
//
// Cesium's own CLAMP_TO_GROUND is not the answer: it resolves a marker against
// whatever tile happened to be loaded when the marker was made and then often
// never revisits it, which measures out as stands 30-50 m in the air and
// others still on the ellipsoid.
//
// Asking the globe for the height under a point does track the surface being
// drawn, to within a metre. But it walks the triangles of the terrain tile it
// lands in and costs about a millisecond, so it can run a few times a second,
// not a few hundred times a frame: a pass over one field's markers measured
// four seconds. So a field is probed in three places and its markers are hung
// on the plane through them - measured across Zurich, Innsbruck, Samedan and
// Sion, that is the ground to within a metre or so, where one height for the
// field would be out by eleven.
function terrainHeight(lon, lat) {
  return scene.globe.getHeight(Cesium.Cartographic.fromDegrees(lon, lat)) ?? 0;
}

// A pin is anything with a settable `position` - a label, a dot, an entity -
// and the place on the ground it belongs to.
function pin(marker, lon, lat) {
  return { marker, lon, lat };
}

const CABIN = Cesium.Color.fromCssColorString('#f2a45c');
const SKY = Cesium.Color.fromCssColorString('#62a9d6');

// ───────────────────────────────────────────────────────────────── state ──

const sim = {           // last packet from the bridge
  t: 0, lat: null, lon: null, altFt: 0, elevM: 0, track: 0, hdgTrue: 0,
  gsKt: 0, connected: false, paused: false, stale: false, route: {},
};
const render = { lat: null, lon: null, altM: 0, track: 0 };   // what we actually draw

let originAp = null, destAp = null;
let appliedRoute = null;
let trail = [];
let totalNm = 0;

// The loaded .fms, if any: legs plus the cumulative along-route distance of
// each one, so progress can follow the actual routing instead of a direct line.
let airportsReady = false;   // true once the server has finished with apt.dat
let plan = null;          // { name, legs: [{ident, lat, lon, ...}], cumNm: [], totalNm }
let planPts = [];         // its legs as Cartesians, built once when the plan loads
let planPos = null;       // { flownNm, toGoNm, legIndex, next } for the current fix

// ───────────────────────────────────────────────────────────────── views ──
// Each view is an offset from the aircraft in its own frame (metres, forward /
// right / up) plus where the camera points. `range` scales with altitude so the
// map view stays sensible from the flare to FL400.

const range = (altM) => clamp(altM * 2.2, 9000, 320000);

const VIEWS = {
  NAV:   { label: 'Map',     fwd: (a) => -0.45 * range(a), up: (a) => 0.72 * range(a), right: 0, pitch: -52, north: false, hdgOff: 0, acf: true },
  NOSE:  { label: 'Forward', fwd: () => 26, up: () => 3.5, right: 0, pitch: -5, north: false, hdgOff: 0, acf: false },
  TAIL:  { label: 'Tail',    fwd: () => -230, up: () => 62, right: 0, pitch: -9, north: false, hdgOff: 0, acf: true },
  WING:  { label: 'Wing',    fwd: () => -18, up: () => 24, right: 95, pitch: -7, north: false, hdgOff: -78, acf: true },
  DOWN:  { label: 'Below',   fwd: () => 0, up: (a) => clamp(a * 1.15, 5000, 90000), right: 0, pitch: -89.5, north: false, hdgOff: 0, acf: true },
  WORLD: { label: 'World',   fwd: () => 0, up: () => 14e6, right: 0, pitch: -89.9, north: true, hdgOff: 0, acf: true, free: true },
};

let viewKey = 'NAV';
let fromKey = 'NAV';
let transitionStart = -1;
let freeCam = false;            // true once a view has handed the camera over
const TRANSITION_MS = 1400;
const easeInOut = (t) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2);

function grabCamera() {          // take the camera back for the frame loop
  freeCam = false;
  camCtrl.enableInputs = false;
  // placeCamera positions in world coordinates, which only means anything
  // while the camera has no reference frame of its own.
  viewer.camera.lookAtTransform(Cesium.Matrix4.IDENTITY);
  $('camHint').hidden = true;
}

function releaseCamera() {       // hand it to the viewer
  freeCam = true;
  camCtrl.enableInputs = true;
  // World roams the globe freely; every other view orbits the aircraft, so it
  // gets a reference frame and keeps following.
  if (!VIEWS[viewKey].free && render.lat != null) {
    viewer.camera.lookAtTransform(bodyFrame(render.lat, render.lon, render.altM, render.track));
  }
  showHint(VIEWS[viewKey].free
    ? 'Drag to orbit · scroll to zoom · click World again to recentre'
    : `Drag to orbit the aircraft · scroll to zoom · click ${VIEWS[viewKey].label} again to reset`);
}

function showHint(text, ms = 7000) {
  const hint = $('camHint');
  hint.textContent = text;
  hint.hidden = false;
  clearTimeout(showHint.t);
  showHint.t = setTimeout(() => { hint.hidden = true; }, ms);
}

function setView(key) {
  if (!VIEWS[key]) return;
  // Re-picking the view you are already in replays the flight out to it, which
  // doubles as "put the camera back on the aircraft" once you have panned away.
  if (key === viewKey && !freeCam) return;
  grabCamera();
  fromKey = viewKey;
  viewKey = key;
  transitionStart = performance.now();
  for (const b of document.querySelectorAll('.views button')) b.classList.toggle('on', b.dataset.view === key);
}

function viewParams(v, altM, track) {
  return {
    fwd: v.fwd(altM), up: v.up(altM), right: v.right,
    pitch: v.pitch,
    heading: v.north ? 0 : track + v.hdgOff,
  };
}

// East/north/up at the aircraft, spun to its track, so "forward" and "right"
// mean the same thing here as they do in the view table. Orbiting inside this
// frame keeps the camera glued to the aircraft through turns.
function bodyFrame(lat, lon, altM, trackDeg) {
  const anchor = Cesium.Cartesian3.fromDegrees(lon, lat, altM);
  const enu = Cesium.Transforms.eastNorthUpToFixedFrame(anchor);
  const spin = Cesium.Matrix4.fromRotationTranslation(
    Cesium.Matrix3.fromRotationZ(-trackDeg * rad), Cesium.Cartesian3.ZERO);
  return Cesium.Matrix4.multiply(enu, spin, new Cesium.Matrix4());
}

// Move the orbit frame to where the aircraft is now, keeping the camera exactly
// where the viewer left it *relative to the aircraft*. lookAtTransform preserves
// the camera's world pose, which would let the aircraft slide out from under it,
// so the local pose is captured first and written straight back. Orientation is
// carried too, not just position — otherwise Cesium re-aims at the frame origin
// and the Forward view ends up staring backwards at its own aircraft.
const camLocal = { p: new Cesium.Cartesian3(), d: new Cesium.Cartesian3(), u: new Cesium.Cartesian3(), r: new Cesium.Cartesian3() };

function reanchor(lat, lon, altM, track) {
  const cam = viewer.camera;
  Cesium.Cartesian3.clone(cam.position, camLocal.p);
  Cesium.Cartesian3.clone(cam.direction, camLocal.d);
  Cesium.Cartesian3.clone(cam.up, camLocal.u);
  Cesium.Cartesian3.clone(cam.right, camLocal.r);
  cam.lookAtTransform(bodyFrame(lat, lon, altM, track));
  Cesium.Cartesian3.clone(camLocal.p, cam.position);
  Cesium.Cartesian3.clone(camLocal.d, cam.direction);
  Cesium.Cartesian3.clone(camLocal.u, cam.up);
  Cesium.Cartesian3.clone(camLocal.r, cam.right);
}

function placeCamera(lat, lon, altM, track) {
  const now = performance.now();
  const a = viewParams(VIEWS[fromKey], altM, track);
  const b = viewParams(VIEWS[viewKey], altM, track);
  let p = b;
  if (transitionStart >= 0) {
    const t = (now - transitionStart) / TRANSITION_MS;
    if (t >= 1) { transitionStart = -1; }
    else {
      const e = easeInOut(clamp(t, 0, 1));
      p = {
        fwd: lerp(a.fwd, b.fwd, e), up: lerp(a.up, b.up, e), right: lerp(a.right, b.right, e),
        pitch: lerp(a.pitch, b.pitch, e), heading: lerpAngle(a.heading, b.heading, e),
      };
    }
  }

  const anchor = Cesium.Cartesian3.fromDegrees(lon, lat, altM);
  const enu = Cesium.Transforms.eastNorthUpToFixedFrame(anchor);
  const th = track * rad;
  // forward = (sin, cos) in east/north; right is 90° clockwise from forward
  const local = new Cesium.Cartesian3(
    p.fwd * Math.sin(th) + p.right * Math.cos(th),
    p.fwd * Math.cos(th) - p.right * Math.sin(th),
    p.up,
  );
  const camPos = Cesium.Matrix4.multiplyByPoint(enu, local, new Cesium.Cartesian3());

  viewer.camera.setView({
    destination: camPos,
    orientation: {
      heading: Cesium.Math.toRadians(p.heading),
      pitch: Cesium.Math.toRadians(p.pitch),
      roll: 0,
    },
  });
}

// ────────────────────────────────────────────────────────────── entities ──

// The icon is a plan-view silhouette on a billboard, so it always faces the
// camera; only its spin is ours to set. Screen-up points along the camera's
// heading, so the nose belongs at (camera heading - track). Reading the heading
// off the camera rather than the view table keeps it honest through transitions
// and while the viewer is orbiting.
function iconRotation() {
  if (render.lat == null) return 0;
  // camera.heading is always a world heading — Cesium computes it against an ENU
  // frame at the camera, whatever camera.transform happens to be — so this one
  // expression covers every view, transitions and orbiting included.
  return viewer.camera.heading - render.track * rad;
}

// Silhouettes are measured, not drawn: every fixed-wing type is the same
// construction — a fuselage spine, a swept wing, a tailplane and optional
// nacelles — inside a 24x24 box with the nose up, so a King Air and an A380
// still read as one family of icons at 34 px. `wing` and `stab` are
// [root leading edge, root trailing edge, tip leading, tip trailing, half
// span]; `pods` and `props` are given for the right-hand side and mirrored.
// `size` is the billboard in pixels, so a 747 isn't drawn a Cessna's size.
const SHAPES = {
  jet:    { size: 34, fw: .95, nose: 1.9, noseLen: 2.6, tail: 21.2,
            wing: [10.6, 14.6, 14.4, 15.4, 9.0], stab: [18.6, 20.4, 20.0, 20.8, 4.2] },
  narrow: { size: 34, fw: .95, nose: 1.9, noseLen: 2.6, tail: 21.2,
            wing: [10.6, 14.6, 14.4, 15.4, 9.0], stab: [18.6, 20.4, 20.0, 20.8, 4.2],
            pods: [[4.6, 10.9, 2.8, .8]] },
  wide:   { size: 38, fw: 1.25, nose: 1.6, noseLen: 3.0, tail: 21.6,
            wing: [9.4, 14.2, 15.0, 16.0, 10.4], stab: [18.4, 20.6, 20.2, 21.0, 5.0],
            pods: [[5.0, 10.9, 3.2, .95]] },
  quad:   { size: 40, fw: 1.25, nose: 1.6, noseLen: 3.0, tail: 21.6,
            wing: [9.4, 14.2, 15.0, 16.0, 10.4], stab: [18.4, 20.6, 20.2, 21.0, 5.0],
            pods: [[4.6, 10.7, 3.0, .88], [7.4, 12.4, 2.8, .8]] },
  rj:     { size: 30, fw: .8, nose: 2.2, noseLen: 2.4, tail: 20.8,
            wing: [11.2, 14.6, 15.0, 15.8, 7.4], stab: [19.4, 20.6, 20.2, 20.9, 3.6],
            pods: [[3.9, 11.7, 2.5, .7]] },
  rear:   { size: 31, fw: .85, nose: 2.0, noseLen: 2.6, tail: 21.0,
            wing: [11.4, 14.6, 15.2, 16.0, 7.6], stab: [19.8, 20.9, 20.4, 21.0, 4.0],
            pods: [[1.75, 16.2, 3.0, .78]] },
  biz:    { size: 28, fw: .72, nose: 2.4, noseLen: 2.6, tail: 20.6,
            wing: [12.2, 15.0, 15.6, 16.2, 6.4], stab: [19.6, 20.6, 20.1, 20.8, 3.4],
            pods: [[1.5, 16.0, 2.6, .66]] },
  tprop:  { size: 30, fw: .9, nose: 2.6, noseLen: 2.4, tail: 20.4,
            wing: [10.0, 12.8, 10.6, 12.4, 9.6], stab: [18.6, 20.0, 18.9, 19.9, 4.4],
            pods: [[4.0, 8.6, 4.4, .62]], props: [[4.0, 8.5, 2.0]] },
  prop:   { size: 26, fw: .82, nose: 3.2, noseLen: 2.0, tail: 20.2,
            wing: [8.4, 11.0, 8.7, 10.8, 8.6], stab: [18.2, 19.8, 18.5, 19.7, 4.6],
            props: [[0, 3.1, 3.0]] },
  fast:   { size: 28, fw: .95, nose: 1.4, noseLen: 4.5, tail: 20.4,
            wing: [9.0, 17.2, 16.2, 17.4, 6.6], stab: [17.0, 19.6, 19.0, 19.9, 4.4] },
  glider: { size: 30, fw: .6, nose: 2.6, noseLen: 2.2, tail: 20.6,
            wing: [9.6, 11.0, 10.2, 10.8, 11.4], stab: [19.2, 20.4, 19.6, 20.3, 3.2] },
  // rotor disc: an outer circle and an inner one wound the other way, which
  // the nonzero fill rule leaves as a ring — then body, boom and tail rotor.
  heli:   { size: 26, custom:
            'M3.4 10.4a8.6 8.6 0 1 1 17.2 0a8.6 8.6 0 1 1-17.2 0Z' +
            'M5.2 10.4a6.8 6.8 0 1 0 13.6 0a6.8 6.8 0 1 0-13.6 0Z' +
            'M9.9 9.4a2.1 2.1 0 0 1 4.2 0v3.3a2.1 2.1 0 0 1-4.2 0Z' +
            'M11.35 13.4h1.3l.3 6.4h-1.9Z' +
            'M9.9 19.4h4.2v1.3H9.9Z' },
};

const n2 = (v) => Math.round(v * 100) / 100;

function silhouette(s) {
  if (s.custom) return s.custom;
  const side = (g) => {                       // one half, nose to tail
    const X = (v) => n2(12 + g * v);
    const [wle, wte, wtle, wtte, wsp] = s.wing;
    const [sle, ste, stle, stte, ssp] = s.stab;
    return [
      [X(s.fw), s.nose + s.noseLen], [X(s.fw), wle],
      [X(wsp), wtle], [X(wsp), wtte], [X(s.fw), wte],
      [X(s.fw), sle], [X(ssp), stle], [X(ssp), stte], [X(s.fw * .75), ste],
    ];
  };
  const R = side(1), L = side(-1).reverse();
  let d = `M12 ${s.nose}Q${n2(12 + s.fw)} ${n2(s.nose + .4)} ${R[0][0]} ${R[0][1]}`;
  for (const p of R.slice(1)) d += `L${p[0]} ${p[1]}`;
  d += `L12 ${s.tail}`;
  for (const p of L) d += `L${p[0]} ${p[1]}`;
  d += `Q${n2(12 - s.fw)} ${n2(s.nose + .4)} 12 ${s.nose}Z`;

  for (const [px, py, pl, pw] of s.pods || []) for (const g of [1, -1]) {
    const x = 12 + g * px;                    // nacelle: only its nose shows
    d += `M${n2(x - pw)} ${n2(py + pl)}L${n2(x - pw)} ${n2(py + pw)}` +
         `Q${n2(x)} ${n2(py - pw * .5)} ${n2(x + pw)} ${n2(py + pw)}` +
         `L${n2(x + pw)} ${n2(py + pl)}Z`;
  }
  for (const [px, py, r] of s.props || []) for (const g of px ? [1, -1] : [1]) {
    const x = 12 + g * px;                    // prop disc, seen from above
    d += `M${n2(x - r)} ${n2(py - .34)}h${n2(2 * r)}a.34 .34 0 0 1 0 .68` +
         `h${n2(-2 * r)}a.34 .34 0 0 1 0-.68Z`;
  }
  return d;
}

// All the sim will tell us is a free-text description ("Boeing 737-800",
// "Cessna 172SP Skyhawk") and an engine count, so match the description
// against the shapes that actually differ from above, most specific first,
// and let the engine count decide when nothing matches. Ordering carries
// weight: 747 before 737-and-friends, CRJ (rear-engined) before the E-jets.
const FAMILIES = [
  [/heli|robinson|\br(22|44|66)\b|bell ?[24]\d\d|ec ?1[23]\d|h1(25|35|45)\b|as3(50|55)|s-?(61|64|70|76|92)\b|uh-?\d|ah-?\d|md ?500|chinook|black ?hawk|sikorsky|agusta|aw1(09|39|69|89)|gazelle|super ?puma|lynx|huey|rotor/, 'heli'],
  [/glider|sailplane|as[kwgh] ?\d\d|ls-?[48]\b|discus|nimbus|ventus|antares|schleicher|schempp|dg-?\d{3}|duo ?d/, 'glider'],
  [/\bf-?(4|5|8|1[145678]|2[02]|35|86|104|111|117)[a-e]?\b|mig-?\d|su-?[23]\d|tomcat|hornet|viper|warthog|a-?10\b|harrier|typhoon|eurofighter|rafale|gripen|tornado|phantom|sr-?71|u-?2\b|t-?38|l-?39|alpha ?jet|concorde|shuttle/, 'fast'],
  [/747|a380|a340|b-?52|c-?5\b|an-?12[45]|an-?225|il-?96|dc-?8|\b70[27]\b|\b720\b|comet/, 'quad'],
  [/7[678]7|a3(00|10|30|50)|md-?11|dc-?10|l-?1011|il-?86|kc-?10|tristar/, 'wide'],
  [/crj|challenger ?[38]|dc-?9|md-?[89]\d|\b717\b|fokker|f-?(28|70|100)\b|bae ?146|avro ?rj|rj ?(70|85|100)|caravelle|tu-?1[35]4|yak-?42|\b727\b/, 'rear'],
  [/e-?jet|e1?[79][05]\b|erj|embraer ?(1[3479]\d|1[79]0|145)|superjet|ssj|arj21/, 'rj'],
  [/learjet|citation|gulfstream|\bg[4-7]\d\d\b|phenom|legacy ?[46]|praetor|hawker ?[48]|falcon ?[5-9]|global ?[5-8]|honda ?jet|vision ?jet|sf-?50|eclipse|premier|beechjet|cj[1-4]\b/, 'biz'],
  [/dash ?8|dhc-?[678]|q[34]00|atr ?[47]2|saab ?(340|2000)|king ?air|beech ?(1900|99)|metroliner|do ?228|twin ?otter|c-?130|hercules|an-?(12|26)\b|jetstream|emb ?120|brasilia|convair|dc-?3|dakota|baron|seneca|duchess|avanti|p-?180|piaggio|shorts ?3|l-?188|electra|turboprop/, 'tprop'],
  [/cessna|\bc-?(1[5-8]\d|20[68])\b|cirrus|sr-?2[02]|piper|cherokee|archer|arrow|saratoga|malibu|bonanza|mooney|diamond|\bda-?[24]0|robin|extra ?3\d\d|pitts|cub|stearman|spitfire|mustang|p-?51|corsair|\brv-?\d|kitfox|maule|husky|waco|columbia|lancair|stinson|aerolite|ultralight|tbm ?[89]\d\d|pc-?(6|12)|caravan|vans|zenith/, 'prop'],
  [/73[0-9]|a3(1[89]|2[0-9])|a22[01]|\bcs-?[13]00\b|75[0-9]|tu-?204|bbj|\bmax ?[789]\b|neo\b/, 'narrow'],
];

function iconFor(descrip, engines) {
  const text = String(descrip || '').toLowerCase();
  for (const [re, key] of FAMILIES) if (re.test(text)) return key;
  const n = engines == null ? -1 : Math.round(engines);   // -1: the sim didn't say
  return n >= 4 ? 'quad' : n === 3 ? 'wide'
    : n === 1 ? 'prop' : n === 0 ? 'glider' : 'jet';
}

const iconCache = {};
const iconUri = (key) => (iconCache[key] ??= 'data:image/svg+xml;base64,' + btoa(
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="64" height="64">` +
  `<path d="${silhouette(SHAPES[key])}" fill="#f2a45c" stroke="#06080c" stroke-width=".5"/></svg>`));

const acfEntity = viewer.entities.add({
  position: new Cesium.CallbackProperty(() =>
    render.lat == null ? undefined : Cesium.Cartesian3.fromDegrees(render.lon, render.lat, render.altM), false),
  billboard: {
    image: iconUri('jet'),
    width: SHAPES.jet.size, height: SHAPES.jet.size,
    rotation: new Cesium.CallbackProperty(() => iconRotation(), false),
    alignedAxis: Cesium.Cartesian3.ZERO,
    disableDepthTestDistance: Number.POSITIVE_INFINITY,
  },
});

// Swap in the silhouette for whatever is loaded in the sim — the map icon and
// the little plane on the progress rail both follow it.
let acfFamily = null;
function setAircraft(descrip, engines) {
  const key = iconFor(descrip, engines);
  if (key === acfFamily) return;
  acfFamily = key;
  acfEntity.billboard.image = iconUri(key);
  acfEntity.billboard.width = acfEntity.billboard.height = SHAPES[key].size;
  $('railAcf').setAttribute('d', silhouette(SHAPES[key]));
}
setAircraft(null, null);

// A CallbackProperty is re-read, re-projected and re-uploaded to the GPU every
// frame, and by the end of a flight this line is thousands of points. It only
// grows once every 1.5 s, so it gets a plain array, replaced when it changes.
const trailLine = viewer.entities.add({   // where we've actually been
  polyline: {
    positions: [],
    width: 2.5,
    arcType: Cesium.ArcType.NONE,
    material: CABIN.withAlpha(0.9),
  },
});

const plannedLine = viewer.entities.add({   // origin -> destination great circle
  show: false,
  polyline: {
    positions: [],          // set in applyRoute; both ends are fixed airports
    width: 1.5,
    arcType: Cesium.ArcType.GEODESIC,
    material: new Cesium.PolylineDashMaterialProperty({ color: SKY.withAlpha(0.55), dashLength: 14 }),
  },
});

// The filed route. Two polylines share the same waypoint list so the part
// already flown can read differently from the part still ahead.
const routeAhead = viewer.entities.add({
  show: false,
  polyline: {
    positions: new Cesium.CallbackProperty(() => planSlice(planPos?.legIndex ?? 0, true), false),
    width: 2,
    arcType: Cesium.ArcType.GEODESIC,
    material: new Cesium.PolylineDashMaterialProperty({ color: SKY.withAlpha(0.75), dashLength: 14 }),
  },
});

const routeFlown = viewer.entities.add({
  show: false,
  polyline: {
    positions: new Cesium.CallbackProperty(() => planSlice(planPos?.legIndex ?? 0, false), false),
    width: 2,
    arcType: Cesium.ArcType.GEODESIC,
    material: CABIN.withAlpha(0.5),
  },
});

// Waypoint dots. Labels only inside ~2500 km so the World view stays readable.
const wpEntities = [];
let wpPins = [];
function drawPlanWaypoints() {
  for (const e of wpEntities) viewer.entities.remove(e);
  wpEntities.length = 0;
  wpPins = [];
  if (!plan) return;
  for (const [i, w] of plan.legs.entries()) {
    if (i === 0 || i === plan.legs.length - 1) continue;   // endpoints get their own markers
    const wp = viewer.entities.add({
      position: Cesium.Cartesian3.fromDegrees(w.lon, w.lat),
      point: {
        pixelSize: 4,
        color: SKY.withAlpha(0.85),
        outlineColor: Cesium.Color.fromCssColorString('#06080c'),
        outlineWidth: 1,
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
      },
      label: {
        text: w.ident,
        font: '400 11px "IBM Plex Mono", monospace',
        fillColor: SKY.withAlpha(0.9),
        pixelOffset: new Cesium.Cartesian2(0, -13),
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
        style: Cesium.LabelStyle.FILL,
        distanceDisplayCondition: new Cesium.DistanceDisplayCondition(0, 2.5e6),
      },
    });
    wpEntities.push(wp);
    wpPins.push(pin(wp, w.lon, w.lat));
  }
  wpCursor = 0;
  tilesMoved = true;
}

// The en-route fixes are scattered across a continent, so there is no one
// probe that places them all, and most of them sit over terrain that has not
// been loaded yet - which reads as sea level. So they go round in a loop, a
// couple on each pass, and a fix that was probed too early is picked up on a
// later lap as the flight brings its ground into view. Nobody can see that
// happening from cruise.
let wpCursor = 0;
function pinSomeWaypoints() {
  for (let n = 0; n < 2 && wpPins.length; n += 1) {
    const { marker, lon, lat } = wpPins[wpCursor % wpPins.length];
    wpCursor = (wpCursor + 1) % wpPins.length;
    marker.position = Cesium.Cartesian3.fromDegrees(lon, lat, terrainHeight(lon, lat));
  }
}

// Positions for the flown (ahead=false) or remaining (ahead=true) part of the
// route, hinged at the aircraft so the two meet exactly where it is now.
// This one *is* read every frame — the hinge follows the aircraft — so only the
// hinge is computed here; the waypoints themselves were projected once.
function planSlice(legIndex, ahead) {
  if (!plan) return [];
  const here = (render.lat != null)
    ? [Cesium.Cartesian3.fromDegrees(render.lon, render.lat)] : [];
  return ahead ? [...here, ...planPts.slice(legIndex + 1)] : [...planPts.slice(0, legIndex + 1), ...here];
}

// The two airport markers are re-read every frame, so the frame only gets to
// look their height up; the probe behind it happens on the pin tick.
const endHeights = new Map();          // icao -> metres

function endpoint(getter, color) {
  return viewer.entities.add({
    show: false,
    position: new Cesium.CallbackProperty(() => {
      const a = getter();
      return a ? Cesium.Cartesian3.fromDegrees(a.lon, a.lat, endHeights.get(a.icao) ?? 0) : undefined;
    }, false),
    point: { pixelSize: 6, color, outlineColor: Cesium.Color.fromCssColorString('#06080c'), outlineWidth: 2, disableDepthTestDistance: Number.POSITIVE_INFINITY },
    label: {
      text: new Cesium.CallbackProperty(() => getter()?.icao ?? '', false),
      font: '500 13px "IBM Plex Mono", monospace',
      fillColor: color,
      pixelOffset: new Cesium.Cartesian2(0, -18),
      disableDepthTestDistance: Number.POSITIVE_INFINITY,
      style: Cesium.LabelStyle.FILL,
    },
  });
}
const originDot = endpoint(() => originAp, CABIN);
const destDot = endpoint(() => destAp, SKY);

// ────────────────────────────────────────────────────────────── geometry ──

function greatCircleNm(a, b) {
  if (!a || !b) return 0;
  const g = new Cesium.EllipsoidGeodesic(
    Cesium.Cartographic.fromDegrees(a.lon, a.lat),
    Cesium.Cartographic.fromDegrees(b.lon, b.lat));
  return g.surfaceDistance / 1852;
}

// ── along-route geometry ──
// Where the aircraft sits on the filed route: the closest point on any leg,
// which is what turns a list of waypoints into distance-to-go and a progress
// bar that respects the actual routing rather than a direct line.

const angDist = (a, b) => {                       // radians between two positions
  const la1 = a.lat * rad, la2 = b.lat * rad, dLa = la2 - la1, dLo = (b.lon - a.lon) * rad;
  const h = Math.sin(dLa / 2) ** 2 + Math.cos(la1) * Math.cos(la2) * Math.sin(dLo / 2) ** 2;
  return 2 * Math.asin(Math.min(1, Math.sqrt(h)));
};

const bearing = (a, b) => {
  const la1 = a.lat * rad, la2 = b.lat * rad, dLo = (b.lon - a.lon) * rad;
  return Math.atan2(Math.sin(dLo) * Math.cos(la2),
    Math.cos(la1) * Math.sin(la2) - Math.sin(la1) * Math.cos(la2) * Math.cos(dLo));
};

const NM = R_EARTH / 1852;                        // radians -> nautical miles

function buildPlanDistances(p) {
  const cumNm = [0];
  for (let i = 1; i < p.legs.length; i++) cumNm.push(cumNm[i - 1] + angDist(p.legs[i - 1], p.legs[i]) * NM);
  return { ...p, cumNm, totalNm: cumNm[cumNm.length - 1] };
}

// Cross-track / along-track projection onto every leg; the nearest one wins.
function locateOnPlan(pos) {
  if (!plan || pos.lat == null) return null;
  let best = null;
  for (let i = 0; i < plan.legs.length - 1; i++) {
    const a = plan.legs[i], b = plan.legs[i + 1];
    const d12 = angDist(a, b);
    if (d12 === 0) continue;
    const d13 = angDist(a, pos);
    const dxt = Math.asin(clamp(Math.sin(d13) * Math.sin(bearing(a, pos) - bearing(a, b)), -1, 1));
    let dat = Math.acos(clamp(Math.cos(d13) / Math.cos(dxt), -1, 1));
    let off;
    if (dat <= 0) { dat = 0; off = d13; }
    else if (dat >= d12) { dat = d12; off = angDist(b, pos); }
    else off = Math.abs(dxt);
    if (!best || off < best.off) best = { off, legIndex: i, alongNm: plan.cumNm[i] + dat * NM };
  }
  if (!best) return null;
  return {
    legIndex: best.legIndex,
    flownNm: best.alongNm,
    toGoNm: Math.max(0, plan.totalNm - best.alongNm),
    offNm: best.off * NM,
    next: plan.legs[best.legIndex + 1] ?? null,
  };
}

function deadReckon(lat, lon, trackDeg, gsKt, dtSec) {
  const d = (gsKt * 0.514444 * dtSec) / R_EARTH;
  if (!isFinite(d) || d <= 0) return { lat, lon };
  const t = trackDeg * rad, la = lat * rad, lo = lon * rad;
  const la2 = Math.asin(Math.sin(la) * Math.cos(d) + Math.cos(la) * Math.sin(d) * Math.cos(t));
  const lo2 = lo + Math.atan2(Math.sin(t) * Math.sin(d) * Math.cos(la),
    Math.cos(d) - Math.sin(la) * Math.sin(la2));
  return { lat: la2 * deg, lon: ((lo2 * deg + 540) % 360) - 180 };
}

// ─────────────────────────────────────────────────────────────── feed ─────

const stream = new EventSource(api('/stream'));
let lastTrailAt = 0;

stream.onmessage = (ev) => {
  const s = JSON.parse(ev.data);
  Object.assign(sim, s, { t: performance.now() });

  if (render.lat == null && s.lat != null) {           // first fix: snap, don't ease
    render.lat = s.lat; render.lon = s.lon;
    render.altM = s.elevM; render.track = s.track;
  }

  const key = `${s.route?.origin ?? ''}>${s.route?.dest ?? ''}@${s.route?.plan ?? ''}`;
  if (key !== appliedRoute) { appliedRoute = key; applyRoute(s.route || {}); }

  // apt.dat has landed. Codes that fell back to the built-in list resolve
  // properly now, and airports that had no layout a moment ago have one.
  if (s.airportsReady && !airportsReady) {
    airportsReady = true;
    for (const [icao, data] of layoutCache) if (data === null) layoutCache.delete(icao);
    nearFrom = null;
    applyRoute(s.route || {});
  }
  updateNearest(s);

  if (s.zuluSec != null && s.dateDays != null) {       // keep the terminator honest
    const year = new Date().getUTCFullYear();
    viewer.clock.currentTime = Cesium.JulianDate.fromDate(
      new Date(Date.UTC(year, 0, 1 + s.dateDays) + s.zuluSec * 1000));
  }

  const now = performance.now();
  if (s.lat != null && now - lastTrailAt > 1500 && !s.paused) {
    lastTrailAt = now;
    trail.push(Cesium.Cartesian3.fromDegrees(s.lon, s.lat, s.elevM));
    if (trail.length > 4000) trail = trail.slice(-4000);
    trailLine.polyline.positions = trail.slice();
  }
};

stream.onerror = () => { sim.connected = false; };

// ─────────────────────────────────────────────────────────── frame loop ───

let lastFrame = performance.now();

function frame() {
  const now = performance.now();
  const dt = Math.min(0.1, (now - lastFrame) / 1000);
  lastFrame = now;

  if (sim.lat != null && render.lat != null) {
    const age = sim.paused ? 0 : (now - sim.t) / 1000;
    const target = deadReckon(sim.lat, sim.lon, sim.track, sim.gsKt, age);

    const k = 1 - Math.exp(-dt / 0.28);   // ~0.28 s time constant, frame-rate safe
    render.lat = lerp(render.lat, target.lat, k);
    render.lon = render.lon + (((target.lon - render.lon + 540) % 360) - 180) * k;
    render.altM = lerp(render.altM, sim.elevM, k);
    render.track = lerpAngle(render.track, sim.track, k);

    if (!freeCam) {
      placeCamera(render.lat, render.lon, render.altM, render.track);
      if (transitionStart < 0) releaseCamera();   // transition landed — let go
    } else if (!VIEWS[viewKey].free) {
      reanchor(render.lat, render.lon, render.altM, render.track);
    }
  }

  acfEntity.billboard.show = VIEWS[viewKey].acf;
  updateCharts(now);
  updatePins(now);
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ─────────────────────────────────────────────────────────────────── ui ───

const fmt = {
  int: (v) => (v == null || !isFinite(v) ? '—' : Math.round(v).toLocaleString('en-US')),
  hm: (h) => {
    if (!isFinite(h) || h <= 0 || h > 24) return '—';
    const m = Math.round(h * 60);
    return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, '0')}`;
  },
  hhmm: (sec) => {
    if (sec == null) return '—';
    const s = ((sec % 86400) + 86400) % 86400;
    return `${String(Math.floor(s / 3600)).padStart(2, '0')}:${String(Math.floor(s / 60) % 60).padStart(2, '0')}`;
  },
  // no timezone database here — longitude/15 is the classic seatback approximation
  localAt: (utcSec, lon) => fmt.hhmm(utcSec + Math.round(lon / 15) * 3600),
  duration: (sec) => {
    if (!isFinite(sec) || sec < 0) return '—';
    const min = Math.round(sec / 60);
    return `${Math.floor(min / 60)} h ${min % 60} min`;
  },
};

const DAY = 86400 * 1000;

function simDate(s, utcSec = s.zuluSec) {
  if (s.dateDays == null || utcSec == null) return null;
  // X-Plane reports the day-of-year offset used by the globe clock above.
  return new Date(Date.UTC(new Date().getUTCFullYear(), 0, 1 + s.dateDays) + utcSec * 1000);
}

function arrivalLocal(s, ete, lon) {
  const now = simDate(s);
  if (!now || !isFinite(ete)) return null;
  const offset = Math.round(lon / 15) * 3600 * 1000;
  const hereOffset = Math.round((s.lon ?? lon) / 15) * 3600 * 1000;
  const arrival = new Date(now.getTime() + ete * 3600 * 1000 + offset);
  const here = new Date(now.getTime() + hereOffset);
  const dayRoll = Math.round((Date.UTC(arrival.getUTCFullYear(), arrival.getUTCMonth(), arrival.getUTCDate())
    - Date.UTC(here.getUTCFullYear(), here.getUTCMonth(), here.getUTCDate())) / DAY);
  const time = `${String(arrival.getUTCHours()).padStart(2, '0')}:${String(arrival.getUTCMinutes()).padStart(2, '0')}`;
  const weekday = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][arrival.getUTCDay()];
  return `${time} ${weekday}${dayRoll ? ` (${dayRoll > 0 ? '+' : ''}${dayRoll})` : ''}`;
}

// NOAA's compact sunrise equation. It is sufficient for a cabin display and
// uses the same simulator date/time that positions the map's terminator.
function sunCountdown(s) {
  const now = simDate(s);
  if (!now || s.lat == null || s.lon == null || Math.abs(s.lat) > 66.5) return '—';
  const event = (sunrise, dayOffset = 0) => {
    const date = new Date(now.getTime() + dayOffset * DAY);
    const n = Math.floor((Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate())
      - Date.UTC(date.getUTCFullYear(), 0, 0)) / DAY);
    const lngHour = s.lon / 15;
    const t = n + ((sunrise ? 6 : 18) - lngHour) / 24;
    const m = (0.9856 * t) - 3.289;
    let l = m + 1.916 * Math.sin(m * rad) + 0.020 * Math.sin(2 * m * rad) + 282.634;
    l = (l + 360) % 360;
    let ra = Math.atan(0.91764 * Math.tan(l * rad)) * deg;
    ra = (ra + 360) % 360;
    ra += Math.round((l - ra) / 90) * 90;
    ra /= 15;
    const sinDec = 0.39782 * Math.sin(l * rad);
    const cosDec = Math.cos(Math.asin(sinDec));
    const cosH = (Math.cos(90.833 * rad) - sinDec * Math.sin(s.lat * rad)) / (cosDec * Math.cos(s.lat * rad));
    if (cosH < -1 || cosH > 1) return null;
    const h = (sunrise ? 360 - Math.acos(cosH) * deg : Math.acos(cosH) * deg) / 15;
    const utc = (h + ra - 0.06571 * t - 6.622 - lngHour + 24) % 24;
    return Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate()) + utc * 3600 * 1000;
  };
  const candidates = [['Sunrise', event(true)], ['Sunset', event(false)],
    ['Sunrise', event(true, 1)], ['Sunset', event(false, 1)]]
    .filter(([, time]) => time != null && time > now.getTime());
  if (!candidates.length) return '—';
  const [name, time] = candidates.sort((a, b) => a[1] - b[1])[0];
  return `${name} in ${fmt.duration((time - now.getTime()) / 1000)}`;
}

function paint() {
  const s = sim;
  // With a plan loaded, distance-to-go follows the filed route; otherwise it is
  // the direct great circle to the destination.
  // Use the eased render position so the drawn hinge and the numbers agree.
  planPos = locateOnPlan({ lat: render.lat ?? s.lat, lon: render.lon ?? s.lon });
  const toGo = planPos ? planPos.toGoNm
    : (destAp && s.lat != null ? greatCircleNm({ lat: s.lat, lon: s.lon }, destAp) : null);
  const ete = toGo != null && s.gsKt > 40 ? toGo / s.gsKt : null;
  const flown = planPos ? planPos.flownNm
    : (totalNm > 0 && toGo != null ? Math.max(0, totalNm - toGo) : null);
  const mach = s.oatC == null || s.tasKt == null || s.tasKt <= 0 || s.oatC <= -273.15 ? null
    : (s.tasKt * 0.514444) / (20.0468 * Math.sqrt(s.oatC + 273.15));
  // Wind headings describe where the wind comes from. Resolve that vector
  // along the aircraft's track: positive is a tailwind.
  const windComponent = s.windKt == null || s.windDir == null ? null
    : -s.windKt * Math.cos((s.windDir - s.track) * rad);

  $('fAlt').textContent = fmt.int(s.altFt);
  $('fGs').textContent = fmt.int(s.gsKt);
  $('fMach').textContent = mach == null || !isFinite(mach) ? '—' : mach.toFixed(2);
  $('fOat').textContent = s.oatC == null ? '—' : Math.round(s.oatC);
  $('fEte').textContent = fmt.hm(ete);

  $('fDist').textContent = toGo == null ? '—' : `${fmt.int(toGo)} nm`;
  $('fFlown').textContent = flown == null ? '—' : `${fmt.int(flown)} nm`;
  $('fTrk').textContent = `${String(Math.round(s.track)).padStart(3, '0')}°`;
  $('fWind').textContent = windComponent == null ? '—'
    : `${windComponent >= 0 ? 'Tailwind' : 'Headwind'} ${Math.round(Math.abs(windComponent))} kt`;
  $('fEta').textContent = (ete != null && destAp) ? arrivalLocal(s, ete, destAp.lon)
    ?? fmt.localAt(s.zuluSec + ete * 3600, destAp.lon) : '—';
  $('fLocal').textContent = s.lon == null ? '—' : fmt.localAt(s.zuluSec, s.lon);
  $('fSun').textContent = sunCountdown(s);
  $('fElapsed').textContent = fmt.duration(s.flightTimeSec);
  $('fUtc').textContent = fmt.hhmm(s.zuluSec);

  if (planPos?.next) {
    const legNm = greatCircleNm({ lat: render.lat ?? s.lat, lon: render.lon ?? s.lon }, planPos.next);
    $('fNext').textContent = `${planPos.next.ident} · ${fmt.int(legNm)} nm`;
  } else {
    $('fNext').textContent = '—';
  }

  if (originAp && s.zuluSec != null) $('originClock').textContent = fmt.localAt(s.zuluSec, originAp.lon);
  if (destAp && s.zuluSec != null) $('destClock').textContent = fmt.localAt(s.zuluSec, destAp.lon);

  if (totalNm > 0 && toGo != null) {
    const f = clamp(1 - toGo / totalNm, 0, 1);
    $('railFlown').style.width = `${f * 100}%`;
    $('railPlane').style.left = `${f * 100}%`;
  }

  $('tailPlate').textContent = [s.model || s.acf, s.tail].filter(Boolean).join('\n');
  setAircraft(s.acf, s.engines);

  const status = $('status');
  const msg = !s.connected ? 'Waiting for X-Plane'
    : s.stale ? 'No data from simulator'
    : s.paused ? 'Simulator paused' : null;
  status.hidden = !msg;
  if (msg) status.textContent = msg;
}
setInterval(paint, 200);

// The data strip is a panel of solid glass, and the imagery credit underneath
// it belongs to the globe's stacking context, where no z-index of ours can
// reach it. So the credit is parked above the strip instead - and the strip
// grows a row on a narrow window, so publish its height rather than guess it.
{
  const strip = document.querySelector('.strip');
  const publish = () => document.documentElement.style.setProperty(
    '--strip-h', `${Math.ceil(strip.getBoundingClientRect().height)}px`);
  new ResizeObserver(publish).observe(strip);
  publish();
}

// ───────────────────────────────────────────────────────────────── route ──

async function lookup(icao) {
  const res = await fetch(api('/airport', { icao }));
  if (!res.ok) throw new Error((await res.json()).error || 'lookup failed');
  return res.json();
}

async function applyRoute(route) {
  originAp = destAp = null;
  totalNm = 0;
  plan = null; planPos = null;

  if (route.plan) {
    try {
      const res = await fetch(api('/plan', { name: route.plan }));
      if (res.ok) plan = buildPlanDistances(await res.json());
    } catch { /* fall back to the direct line */ }
  }
  planPts = plan ? plan.legs.map((w) => Cesium.Cartesian3.fromDegrees(w.lon, w.lat)) : [];
  drawPlanWaypoints();
  routeAhead.show = routeFlown.show = !!plan;

  try { if (route.origin) originAp = await lookup(route.origin); } catch { /* leave blank */ }
  try { if (route.dest) destAp = await lookup(route.dest); } catch { /* leave blank */ }

  $('originIcao').textContent = originAp?.icao ?? route.origin ?? '– – – –';
  $('originCity').textContent = originAp?.name ?? (route.origin ? 'unknown code' : 'set origin');
  $('destIcao').textContent = destAp?.icao ?? route.dest ?? '– – – –';
  $('destCity').textContent = destAp?.name ?? (route.dest ? 'unknown code' : 'set destination');

  // A plan's endpoints come from its own ADEP/ADES, so fall back to those when
  // the airport index doesn't know a code.
  if (plan) {
    originAp ??= { icao: plan.adep, name: plan.adep, ...plan.legs[0] };
    destAp ??= { icao: plan.ades, name: plan.ades, ...plan.legs[plan.legs.length - 1] };
  }

  originDot.show = !!originAp;
  destDot.show = !!destAp;
  plannedLine.show = !plan && !!(originAp && destAp);   // the direct line is the no-plan case
  plannedLine.polyline.positions = plannedLine.show
    ? Cesium.Cartesian3.fromDegreesArray([originAp.lon, originAp.lat, destAp.lon, destAp.lat]) : [];
  totalNm = plan ? plan.totalNm : greatCircleNm(originAp, destAp);

  // The airport diagrams follow the route: exactly its two ends, redrawn
  // whenever it changes. Nothing waits on this - it is a background fetch.
  syncCharts();
  if (!card.hidden) paintCard();
}

const sheet = $('sheet');

// Flight plans the server can see: X-Plane's own "Output/FMS plans", and
// the app's data folder. Picking one loads its full routing.
async function fillPlans() {
  const box = $('plans');
  let list = [];
  try { list = (await (await fetch(api('/plans'))).json()).plans || []; } catch { /* none */ }
  box.hidden = false;

  // Plans are read from disk each time this opens, so a file dropped in while
  // the app is running shows up on the next visit - nothing to restart. With
  // none to show, say where to put one rather than showing an empty box.
  if (!list.length) {
    const hint = document.createElement('p');
    hint.className = 'plans-empty';
    hint.textContent = 'No filed flight plans found.';
    try {
      const folders = (await (await fetch(api('/state'))).json()).map.plan_folders || [];
      if (folders.length) hint.textContent += ` Drop a .fms in ${folders[0]}`;
    } catch { /* the hint is optional */ }
    box.replaceChildren(hint);
    return;
  }

  box.replaceChildren(...list.map((p) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'plan' + (plan?.name === p.name ? ' on' : '');
    b.innerHTML = `<span class="pr">${p.adep ?? '????'} → ${p.ades ?? '????'}</span>`
      + `<span class="pn">${p.name} · ${p.legs} waypoints</span>`;
    b.onclick = () => setRoute({ plan: p.name });
    return b;
  }));
}

const openSheet = () => {
  $('inOrigin').value = originAp?.icao ?? '';
  $('inDest').value = destAp?.icao ?? '';
  $('routeErr').hidden = true;
  sheet.hidden = false;
  fillPlans();
  $('inOrigin').focus();
};
loadBriefing();
$('originBtn').onclick = openSheet;
$('destBtn').onclick = openSheet;
sheet.onclick = (e) => { if (e.target === sheet) sheet.hidden = true; };

async function setRoute(body) {
  const res = await fetch(api('/route'), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const route = await res.json();
  if (!res.ok) return showErr(route.error || 'could not set the route');
  appliedRoute = `${route.origin ?? ''}>${route.dest ?? ''}@${route.plan ?? ''}`;
  await applyRoute(route);
  trail = [];
  if (body.origin && !originAp) return showErr(`${body.origin.toUpperCase()} isn't in X-Plane's airport data.`);
  if (body.dest && !destAp) return showErr(`${body.dest.toUpperCase()} isn't in X-Plane's airport data.`);
  sheet.hidden = true;
}

$('routeForm').onsubmit = (e) => {
  e.preventDefault();
  return setRoute({ origin: $('inOrigin').value.trim(), dest: $('inDest').value.trim() });
};

function showErr(text) { const el = $('routeErr'); el.textContent = text; el.hidden = false; }

$('useNearest').onclick = async () => {
  const res = await fetch(api('/nearest'));
  if (!res.ok) return showErr('No airport within 30 nm of the aircraft.');
  $('inOrigin').value = (await res.json()).icao;
  trail = [];
};

// ─────────────────────────────────────────────────────── airport charts ──

/* The field itself, drawn from the sim's own apt.dat: pavement, runways, the
 * painted markings and every stand. The server hands over one airport at a
 * time as flat coordinate arrays, and the whole lot goes on the globe as
 * ground primitives - draped on the terrain rather than floated above it, so
 * nothing z-fights with the imagery underneath at any altitude.
 *
 * Only the two ends of the route are ever drawn, and only from close in:
 * a chart is a megabyte of geometry and is meaningless from FL350.
 */

const CHART_SUPPORTED = Cesium.GroundPrimitive.isSupported(scene)
  && Cesium.GroundPolylinePrimitive.isSupported(scene);

// Below this the field is worth drawing; above it, it is a smudge. Charts are
// built once and then just shown and hidden as the aircraft comes and goes.
const CHART_RANGE_M = 55000;

// apt.dat surface codes. 1-5 are the classic set, 20-38 the XP12 variants of
// the same materials, so both collapse to the handful of colours a chart uses.
// These are lighter than real tarmac on purpose: the diagram has to read as a
// chart over a night basemap and over satellite imagery alike, and a true
// asphalt grey disappears into both.
function surfaceColour(code) {
  if (code === 3 || (code >= 26 && code <= 28)) return '#3c5b36';     // grass
  if (code === 4 || code === 29 || code === 30) return '#6b5238';     // dirt
  if (code === 5 || (code >= 31 && code <= 33)) return '#6d7074';     // gravel
  if (code === 12 || code === 34 || code === 35) return '#8a7a52';    // lakebed
  if (code === 13) return '#1d4569';                                  // water
  if (code === 14 || (code >= 36 && code <= 38)) return '#aebfca';    // snow, ice
  if (code === 2 || (code >= 23 && code <= 25) || code === 51) return '#787e87';  // concrete
  return '#4a4f57';                                                   // asphalt
}

// Painted markings. apt.dat numbers them by exact pattern - forty-odd of them
// - but at map scale only the families read: taxiway guidance is yellow, a
// hold short line is amber, runway and apron paint is white.
const HOLD = new Set([4, 5, 6, 7, 11, 12, 13, 14, 54, 55, 56, 57, 61, 62, 63, 64]);
const TAXI = new Set([1, 2, 3, 8, 9, 10, 19, 51, 52, 53, 58, 59, 60]);

function lineStyle(t) {
  if (HOLD.has(t)) return { colour: '#e8913f', width: 2.5 };
  if (TAXI.has(t)) return { colour: '#d4ad35', width: 2 };
  if (t >= 20 && t <= 25) return { colour: '#c9d2de', width: 2 };
  if (t >= 30 && t <= 32) return { colour: '#c4483c', width: 2 };
  return null;                       // shoulders and the rest: not worth a draw
}

const STAND_COLOURS = { gate: '#7cc0ea', hangar: '#9dabc0', misc: '#7b8799' };

const charts = new Map();            // icao -> { data, prims, lat, lon }
const layoutCache = new Map();       // icao -> layout json, or null if it has none

async function getLayout(icao) {
  if (layoutCache.has(icao)) return layoutCache.get(icao);
  let data = null;
  try {
    const res = await fetch(api('/layout', { icao }));
    if (res.ok) data = await res.json();
  } catch { /* the chart is an extra; the map works without it */ }
  // The page connects seconds before apt.dat finishes parsing, so an early
  // miss means "not yet", not "never". Remembering it would leave the field
  // blank for the rest of the flight.
  if (data || airportsReady) {
    // A parsed layout is up to a megabyte, and a low leg passes a lot of
    // fields, so only the last few are kept.
    if (layoutCache.size >= 8) layoutCache.delete(layoutCache.keys().next().value);
    layoutCache.set(icao, data);
  }
  return data;
}

function carts(flat) {
  return Cesium.Cartesian3.fromDegreesArray(flat);
}

function fill(instances, flat, colour) {
  if (!flat || flat.length < 6) return;
  instances.push(new Cesium.GeometryInstance({
    geometry: new Cesium.PolygonGeometry({
      polygonHierarchy: new Cesium.PolygonHierarchy(carts(flat)),
    }),
    attributes: { color: Cesium.ColorGeometryInstanceAttribute.fromColor(colour) },
  }));
}

function buildChart(d) {
  const prims = new Cesium.PrimitiveCollection();
  const pins = [];
  const faces = [];
  const decks = [];      // runways and pads, kept apart so they draw on top
  const strokes = [];

  for (const pav of d.pavements) {
    if (!pav.rings.length || pav.rings[0].length < 6) continue;
    // The first ring is the outline; the rest are the holes punched in it -
    // the order apt.dat writes them in.
    const holes = pav.rings.slice(1).filter((r) => r.length >= 6)
      .map((r) => new Cesium.PolygonHierarchy(carts(r)));
    faces.push(new Cesium.GeometryInstance({
      geometry: new Cesium.PolygonGeometry({
        polygonHierarchy: new Cesium.PolygonHierarchy(carts(pav.rings[0]), holes),
      }),
      attributes: {
        color: Cesium.ColorGeometryInstanceAttribute.fromColor(
          Cesium.Color.fromCssColorString(surfaceColour(pav.surface)).withAlpha(0.95)),
      },
    }));
  }

  // Runways read as the darkest surface, the way they do on a real chart.
  // Apron pavement often overlaps them in apt.dat, so they go in a primitive
  // of their own rather than trusting the draw order inside one batch.
  const tarmac = Cesium.Color.fromCssColorString('#2c3037').withAlpha(0.98);
  for (const rwy of d.runways) fill(decks, rwy.poly, tarmac);
  for (const pad of d.helipads) fill(decks, pad.poly, tarmac);

  for (const line of d.lines) {
    const style = lineStyle(line.t);
    if (!style || line.c.length < 4) continue;
    strokes.push(new Cesium.GeometryInstance({
      geometry: new Cesium.GroundPolylineGeometry({ positions: carts(line.c), width: style.width }),
      attributes: {
        color: Cesium.ColorGeometryInstanceAttribute.fromColor(
          Cesium.Color.fromCssColorString(style.colour)),
      },
    }));
  }

  // The centreline is not painted in apt.dat - it comes with the runway
  // texture - so it is drawn from the thresholds instead.
  for (const rwy of d.runways) {
    const [a, b] = rwy.ends;
    strokes.push(new Cesium.GeometryInstance({
      geometry: new Cesium.GroundPolylineGeometry({
        positions: Cesium.Cartesian3.fromDegreesArray([a.lon, a.lat, b.lon, b.lat]),
        width: 2,
      }),
      attributes: {
        color: Cesium.ColorGeometryInstanceAttribute.fromColor(
          Cesium.Color.fromCssColorString('#e8eef7').withAlpha(0.7)),
      },
    }));
  }

  for (const batch of [faces, decks]) {
    if (!batch.length) continue;
    prims.add(new Cesium.GroundPrimitive({
      geometryInstances: batch, classificationType: Cesium.ClassificationType.TERRAIN,
    }));
  }
  if (strokes.length) {
    prims.add(new Cesium.GroundPolylinePrimitive({
      geometryInstances: strokes, appearance: new Cesium.PolylineColorAppearance(),
      classificationType: Cesium.ClassificationType.TERRAIN,
    }));
  }

  // Stands and runway ends are labels, not geometry: they have to stay legible
  // whatever the camera is doing, and a label collection batches hundreds of
  // them into one draw.
  const labels = prims.add(new Cesium.LabelCollection());
  const dots = prims.add(new Cesium.PointPrimitiveCollection());
  const near = (far) => new Cesium.DistanceDisplayCondition(0, far);

  for (const rwy of d.runways) {
    for (const end of rwy.ends) {
      if (!end.name) continue;
      pins.push(pin(labels.add({
        position: Cesium.Cartesian3.fromDegrees(end.lon, end.lat),
        text: end.name,
        font: '500 13px "IBM Plex Mono", monospace',
        fillColor: Cesium.Color.fromCssColorString('#e8eef7'),
        outlineColor: Cesium.Color.fromCssColorString('#06080c'),
        outlineWidth: 3, style: Cesium.LabelStyle.FILL_AND_OUTLINE,
        distanceDisplayCondition: near(CHART_RANGE_M),
        disableDepthTestDistance: Number.POSITIVE_INFINITY,
      }), end.lon, end.lat));
    }
  }

  for (const stand of d.starts) {
    const colour = Cesium.Color.fromCssColorString(
      STAND_COLOURS[stand.kind === 'gate' ? 'gate' : stand.kind === 'hangar' ? 'hangar' : 'misc']);
    pins.push(pin(dots.add({
      position: Cesium.Cartesian3.fromDegrees(stand.lon, stand.lat),
      pixelSize: 4, color: colour.withAlpha(0.9),
      outlineColor: Cesium.Color.fromCssColorString('#06080c'), outlineWidth: 1,
      distanceDisplayCondition: near(9000),
      disableDepthTestDistance: Number.POSITIVE_INFINITY,
    }), stand.lon, stand.lat));
    if (!stand.name) continue;
    pins.push(pin(labels.add({
      position: Cesium.Cartesian3.fromDegrees(stand.lon, stand.lat),
      text: stand.name,
      font: '400 10px "IBM Plex Mono", monospace',
      fillColor: colour, outlineColor: Cesium.Color.fromCssColorString('#06080c'),
      outlineWidth: 2.5, style: Cesium.LabelStyle.FILL_AND_OUTLINE,
      pixelOffset: new Cesium.Cartesian2(0, -11),
      // Close enough to be taxiing: a whole apron's worth of stand names at
      // once is unreadable, and nothing needs them from the air.
      distanceDisplayCondition: near(1500),
      disableDepthTestDistance: Number.POSITIVE_INFINITY,
    }), stand.lon, stand.lat));
  }

  prims.show = false;
  return { prims, pins, probes: probeSpots(pins) };
}

let chartsWanted = true;

/** The airports worth having a chart for right now. */
const wanted = () => new Set([originAp?.icao, destAp?.icao, nearAp?.icao].filter(Boolean));

async function ensureChart(icao) {
  if (!icao || !CHART_SUPPORTED || charts.has(icao)) return;
  const data = await getLayout(icao);
  // The fetch took a moment, and the aircraft has been moving: check the
  // field is still one we want before spending geometry on it. Without this
  // a descent past a string of small airports leaves every one of them on
  // the globe, because each sync started before the last one finished.
  if (!data || charts.has(icao) || !wanted().has(icao)) return;
  const { prims, pins, probes } = buildChart(data);
  const chart = { data, prims, pins, probes, probeH: [NaN, NaN, NaN],
                  lat: data.lat, lon: data.lon };
  charts.set(icao, chart);
  scene.primitives.add(prims);
  pinChart(chart);
}

// The field the aircraft is at or approaching. Charts are worth drawing for
// it whether or not it is on the route: a local hop, a diversion, or just
// sitting on a stand before a route has been set at all.
let nearAp = null;
let nearFrom = null;      // where we last asked from, so we ask again rarely

async function updateNearest(s) {
  if (s.lat == null || !(s.onGround || (s.aglFt ?? 1e9) < 12000)) {
    if (nearAp) { nearAp = null; nearFrom = null; syncCharts(); }
    return;
  }
  const here = { lat: s.lat, lon: s.lon };
  if (nearFrom && greatCircleNm(nearFrom, here) < 5) return;
  nearFrom = here;
  let found = null;
  try {
    const res = await fetch(api('/nearest'));
    if (res.ok) found = await res.json();
  } catch { /* the chart is an extra */ }
  if (found?.icao !== nearAp?.icao) {
    nearAp = found;
    syncCharts();
    if (!card.hidden && cardTab === 'here') paintCard();
  }
}

/** Keep the route's ends and the nearest field loaded, and drop anything else. */
async function syncCharts() {
  const keep = wanted();
  for (const [icao, chart] of charts) {
    if (keep.has(icao)) continue;
    scene.primitives.remove(chart.prims);
    charts.delete(icao);
  }
  for (const icao of keep) await ensureChart(icao);
}

// Shown by proximity rather than by altitude: taxiing at Zurich should not
// light up Dubai, and an approach from 20 nm out should already show the field.
let lastChartCheck = 0;
function updateCharts(now) {
  if (now - lastChartCheck < 400) return;
  lastChartCheck = now;
  const camera = scene.camera.positionCartographic;
  for (const chart of charts.values()) {
    const want = chartsWanted && chart.lat != null
      && greatCircleNm({ lat: Cesium.Math.toDegrees(camera.latitude), lon: Cesium.Math.toDegrees(camera.longitude) },
                       { lat: chart.lat, lon: chart.lon }) * 1852 < CHART_RANGE_M;
    if (chart.prims.show === want) continue;
    chart.prims.show = want;
    // A field can have been built from a long way off, on terrain that was
    // still a smooth guess. Re-pin it the moment it is worth looking at.
    if (want) pinChart(chart);
  }
}

/* Three spots on the field, as far apart as its own markers are: the two
 * furthest from each other, then whatever lies furthest off the line between
 * them, so the triangle has area and the plane through it is defined. */
function probeSpots(pins) {
  if (pins.length < 3) return pins.length ? [pins[0], pins[0], pins[0]] : [];
  const gap = (p, q) => (p.lon - q.lon) ** 2 + (p.lat - q.lat) ** 2;
  const furthestFrom = (from) => pins.reduce((best, p) => (gap(p, from) > gap(best, from) ? p : best));
  const a = furthestFrom(pins[0]);
  const b = furthestFrom(a);
  const offLine = (p) => Math.abs((b.lon - a.lon) * (p.lat - a.lat) - (b.lat - a.lat) * (p.lon - a.lon));
  return [a, b, pins.reduce((best, p) => (offLine(p) > offLine(best) ? p : best))];
}

/** Hang every marker on a field from the plane the field is drawn on. */
function pinChart(chart) {
  const [a, b, c] = chart.probes;
  if (!a) return;
  const ha = terrainHeight(a.lon, a.lat);
  const hb = terrainHeight(b.lon, b.lat);
  const hc = terrainHeight(c.lon, c.lat);
  const was = chart.probeH;
  if (Math.abs(ha - was[0]) < 0.5 && Math.abs(hb - was[1]) < 0.5 && Math.abs(hc - was[2]) < 0.5) {
    return;                                     // the ground under it has not moved
  }
  chart.probeH = [ha, hb, hc];

  // The plane, in degrees of lon and lat. A degenerate triangle - one stand, or
  // three in a row - leaves the field flat at the first probe's height.
  const x1 = b.lon - a.lon, y1 = b.lat - a.lat;
  const x2 = c.lon - a.lon, y2 = c.lat - a.lat;
  const det = x1 * y2 - x2 * y1;
  const dLon = det && ((hb - ha) * y2 - (hc - ha) * y1) / det;
  const dLat = det && ((hc - ha) * x1 - (hb - ha) * x2) / det;
  // One probe landing on a hangar roof or a berm must not tilt the whole field
  // off the map, so nothing strays far outside the heights actually measured.
  const lo = Math.min(ha, hb, hc) - 25, hi = Math.max(ha, hb, hc) + 25;

  for (const p of chart.pins) {
    const h = clamp(ha + dLon * (p.lon - a.lon) + dLat * (p.lat - a.lat), lo, hi);
    p.marker.position = Cesium.Cartesian3.fromDegrees(p.lon, p.lat, h);
  }
}

// Terrain refines as the camera moves, and the ground under a field can come
// up or down by tens of metres as it does, so everything pinned to it is
// re-probed once a second. Not on the tile-load event: that never reports an
// empty queue while the camera keeps moving, which is exactly when the ground
// is changing. The event only says that something arrived - a still scene with
// its tiles in probes nothing at all.
let tilesMoved = true;
scene.globe.tileLoadProgressEvent.addEventListener(() => { tilesMoved = true; });

function pinsWanted() {
  if (tilesMoved) return true;
  return [originAp, destAp].some((ap) => ap && !endHeights.has(ap.icao));
}

let lastPin = 0;
function updatePins(now) {
  if (now - lastPin < 1000 || !pinsWanted()) return;
  lastPin = now;
  tilesMoved = false;
  for (const chart of charts.values()) if (chart.prims.show) pinChart(chart);
  for (const ap of [originAp, destAp]) {
    if (ap) endHeights.set(ap.icao, terrainHeight(ap.lon, ap.lat));
  }
  pinSomeWaypoints();
}

// ───────────────────────────────────────────────────────── airport card ──

const card = $('aptCard');
let cardTab = 'origin';

const fmtInt = (v) => (v == null ? '—' : Math.round(v).toLocaleString('en-US'));
const hhmm = (sec) => (sec == null ? '—'
  : `${Math.floor(sec / 3600)}:${String(Math.floor((sec % 3600) / 60)).padStart(2, '0')}`);

function row(cells) {
  return `<tr>${cells.map((c, i) => `<td${i ? ' class="n"' : ''}>${c}</td>`).join('')}</tr>`;
}

function airportCard(d, fallback) {
  if (!d) {
    return `<h3>${fallback?.icao ?? '– – – –'}</h3>`
      + `<p class="sub">${fallback?.name ?? 'Not set'}</p>`
      + `<p class="note">${cardTab === 'here'
          ? 'No airport within 30 nm of the aircraft.'
          : 'No layout for this airport. X-Plane\'s airport data is still '
            + 'loading, or this field is not in it.'}</p>`;
  }
  const where = [d.city, d.country].filter(Boolean).join(', ');
  const rwys = d.runways.map((r) => row([
    `${r.ends[0].name}/${r.ends[1].name}`,
    `${fmtInt(r.lengthM)} m`, `${fmtInt(r.widthM)} m`,
    r.edgeLights ? 'lit' : '—',
  ])).join('');
  const freqs = d.freqs.map((f) => row([
    f.name || f.kind, f.mhz.toFixed(3),
  ])).join('');
  const gates = d.starts.filter((s) => s.kind === 'gate').length;

  return `<h3>${d.icao}</h3>`
    + `<p class="sub">${d.name}${where ? ` · ${where}` : ''} · ${fmtInt(d.elevFt)} ft</p>`
    + (rwys ? `<p class="grp">Runways</p><table><thead><tr><th>Ident</th>`
        + `<th class="n">Length</th><th class="n">Width</th><th class="n">Lights</th></tr></thead>`
        + `<tbody>${rwys}</tbody></table>` : '')
    + (freqs ? `<p class="grp">Frequencies</p><table><tbody>${freqs}</tbody></table>` : '')
    + '<p class="grp">Parking</p>'
    + `<dl class="kv"><dt>Gates</dt><dd>${gates}</dd>`
    + `<dt>Other stands</dt><dd>${d.starts.length - gates}</dd>`
    + `<dt>Helipads</dt><dd>${d.helipads.length}</dd></dl>`;
}

let briefing = null;

function briefingCard() {
  if (!briefing) {
    return '<h3>Briefing</h3><p class="sub">No SimBrief plan imported</p>'
      + '<p class="note">Open the route sheet with R and import your latest OFP '
      + 'with your SimBrief pilot ID.</p>';
  }
  const b = briefing;
  const u = b.units === 'lbs' ? 'lb' : 'kg';
  const kv = (pairs) => `<dl class="kv">${pairs
    .filter(([, v]) => v !== '—' && v != null)
    .map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;

  return `<h3>${b.callsign ?? b.flightNumber ?? 'OFP'}</h3>`
    + `<p class="sub">${[b.aircraftType, b.registration, b.airac && `AIRAC ${b.airac}`]
        .filter(Boolean).join(' · ')}</p>`
    + '<p class="grp">Flight</p>'
    + kv([
      ['From', b.origin ? `${b.origin.icao}${b.origin.rwy ? ` RW${b.origin.rwy}` : ''}` : '—'],
      ['To', b.destination ? `${b.destination.icao}${b.destination.rwy ? ` RW${b.destination.rwy}` : ''}` : '—'],
      ['Alternate', b.alternate?.icao ?? null],
      ['Cruise', b.cruiseFt ? `FL${Math.round(b.cruiseFt / 100)}` : '—'],
      ['Cost index', b.costIndex ?? null],
      ['Distance', b.distanceNm ? `${fmtInt(b.distanceNm)} nm` : '—'],
      ['Time enroute', hhmm(b.eteSec)],
    ])
    + '<p class="grp">Fuel</p>'
    + kv([
      ['Block', b.fuel.plan_ramp != null ? `${fmtInt(b.fuel.plan_ramp)} ${u}` : '—'],
      ['Trip', b.fuel.enroute_burn != null ? `${fmtInt(b.fuel.enroute_burn)} ${u}` : '—'],
      ['Contingency', b.fuel.contingency != null ? `${fmtInt(b.fuel.contingency)} ${u}` : '—'],
      ['Alternate', b.fuel.alternate_burn != null ? `${fmtInt(b.fuel.alternate_burn)} ${u}` : '—'],
      ['Reserve', b.fuel.reserve != null ? `${fmtInt(b.fuel.reserve)} ${u}` : '—'],
    ])
    + '<p class="grp">Weights</p>'
    + kv([
      ['Passengers', b.weights.pax_count != null ? fmtInt(b.weights.pax_count) : '—'],
      ['Payload', b.weights.payload != null ? `${fmtInt(b.weights.payload)} ${u}` : '—'],
      ['Zero fuel', b.weights.est_zfw != null ? `${fmtInt(b.weights.est_zfw)} ${u}` : '—'],
      ['Take-off', b.weights.est_tow != null ? `${fmtInt(b.weights.est_tow)} ${u}` : '—'],
      ['Landing', b.weights.est_ldw != null ? `${fmtInt(b.weights.est_ldw)} ${u}` : '—'],
    ])
    + (b.route ? `<p class="grp">Route</p><p class="rt">${b.route}</p>` : '');
}

async function paintCard() {
  const body = $('aptBody');
  for (const b of $('aptTabs').children) b.classList.toggle('on', b.dataset.tab === cardTab);
  if (cardTab === 'brief') {
    if (!briefing) await loadBriefing();
    body.innerHTML = briefingCard();
    return;
  }
  const end = cardTab === 'origin' ? originAp : cardTab === 'dest' ? destAp : nearAp;
  body.innerHTML = airportCard(end ? await getLayout(end.icao) : null, end);
}

// Which tab to land on. Opening the card should answer the question you had
// when you reached for it, and that changes with the phase of the flight: on
// the ground or on approach it is the field under you, in the air it is where
// you are going, and the origin is only interesting before you have left it.
function defaultTab() {
  if (nearAp) return 'here';
  if (destAp && !sim.onGround) return 'dest';
  return originAp ? 'origin' : 'here';
}

function toggleCard(open, tab) {
  const opening = card.hidden;
  card.hidden = open === undefined ? !card.hidden : !open;
  $('aptBtn').classList.toggle('on', !card.hidden);
  // A tab chosen by hand holds while the card stays open; a fresh open picks
  // again, because by then the aircraft has usually moved on. A caller with
  // something specific to show - a SimBrief import - says so.
  if (!card.hidden) {
    if (tab || opening) cardTab = tab || defaultTab();
    paintCard();
  }
}

if (!CHART_SUPPORTED) showHint('This browser cannot draw airport diagrams.', 9000);

$('aptBtn').onclick = () => toggleCard();
$('aptClose').onclick = () => toggleCard(false);
for (const b of $('aptTabs').children) {
  b.onclick = () => { cardTab = b.dataset.tab; paintCard(); };
}

// ─────────────────────────────────────────────────────────────  simbrief ──

async function loadBriefing() {
  try {
    const data = await (await fetch(api('/briefing'))).json();
    briefing = data.briefing || null;
    if (data.pilotId && !$('inSbId').value) $('inSbId').value = data.pilotId;
  } catch { /* the briefing is an extra */ }
}

$('sbBtn').onclick = async () => {
  const button = $('sbBtn');
  const id = $('inSbId').value.trim();
  button.disabled = true;
  button.textContent = 'Fetching…';
  try {
    const res = await fetch(api('/simbrief'), {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pilotId: id }),
    });
    const data = await res.json();
    if (!res.ok) { showErr(data.error || 'SimBrief import failed.'); return; }
    briefing = data.briefing;
    appliedRoute = `${data.route.origin ?? ''}>${data.route.dest ?? ''}@${data.route.plan ?? ''}`;
    await applyRoute(data.route);
    trail = [];
    sheet.hidden = true;
    toggleCard(true, 'brief');
  } catch {
    showErr('Could not reach SimBrief.');
  } finally {
    button.disabled = false;
    button.textContent = 'Import latest OFP';
  }
};


// ─────────────────────────────────────────────────────────── interaction ──

for (const b of document.querySelectorAll('.views button')) b.onclick = () => setView(b.dataset.view);

const ORDER = ['NAV', 'NOSE', 'TAIL', 'WING', 'DOWN', 'WORLD'];
addEventListener('keydown', (e) => {
  if (sheet.hidden === false && e.key === 'Escape') { sheet.hidden = true; return; }
  if (card.hidden === false && e.key === 'Escape') { toggleCard(false); return; }
  if (e.target.tagName === 'INPUT') return;
  if (e.key === 'a' || e.key === 'A') toggleCard();
  if (e.key === 'c' || e.key === 'C') {
    chartsWanted = !chartsWanted;
    showHint(`Airport diagrams ${chartsWanted ? 'on' : 'off'}`);
  }
  if (e.key >= '1' && e.key <= '6') setView(ORDER[Number(e.key) - 1]);
  if (e.key === 'r' || e.key === 'R') openSheet();
  if (e.key === 'l' || e.key === 'L') {
    labelPref = labelsWanted() ? 'off' : 'on';
    try { localStorage.setItem('ife-labels', labelPref); } catch { /* private mode */ }
    applyLabels();
    showHint(`${LABELS.label} ${labelPref}`);
  }
  if (e.key === 'm' || e.key === 'M') {
    const keys = Object.keys(BASEMAPS);
    setBasemap(keys[(keys.indexOf(mapKey) + 1) % keys.length]);
  }
  if (e.key === 't' || e.key === 'T') {
    terrainWanted = !terrainWanted;
    try { localStorage.setItem('ife-terrain', terrainWanted ? 'on' : 'off'); } catch { /* private mode */ }
    applyTerrain();
    showHint(`Terrain ${terrainWanted ? 'on' : 'off'}`);
  }
  if (e.key === 'f' || e.key === 'F') {
    document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen();
  }
});
