import {
  Odometer, addReading, batteryNow, byPrice, consumption, distance, makeLine, markCheapest, markExtraCharges,
  planCharges, preferCar, project, sameRoute, secondsAt, sharedPlace, sortOut, upcoming,
} from "./engine.js";
import { TripMap, loadGoogle } from "./map.js";

const REFRESH_MS = 5 * 60 * 1000;
const RETRY_MS = 45 * 1000;
const BATTERY_MS = 2 * 60 * 1000; // the server asks the car every ten minutes at most
const OFF_ROUTE_M = 300;
const KEEP_MS = 30 * 24 * 3600 * 1000;
const RESUME_MS = 12 * 3600 * 1000;
const DEFAULTS = { minPowerKw: 150, maxDetourMin: 5, atStop: 15, atEnd: 15, chargeTo: 100, view: "map", sort: "time" };

const $ = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`);
const wide = matchMedia("(min-width: 900px)");

const state = {
  settings: { ...DEFAULTS, ...load("settings") },
  destination: null, // {id, name}
  origin: null, // place typed as departure; null = current position
  trip: null, // {id, calculatedAt, destination, consumption, routes: [{name, lengthM, seconds, line, profile, stops, drawn}]}
  route: 0,
  stop: null, // id of the charger touched
  amenities: new Map(),
  busy: null, // text shown while something is being worked out
  approximate: false, // times worked out here, without traffic
  driving: false,
  position: null, // {lat, lng, heading, time}
  alongM: 0,
  odometer: new Odometer(load("odometer")),
  readings: load("readings") || [],
  car: { connected: false },
  offRoute: 0,
  nextRefresh: Infinity,
  refreshing: false,
  drawnAt: 0,
  problem: null, // null | "offline" | "session" | text from the server
};

const route = () => state.trip?.routes[state.route] ?? null;

// ---------------------------------------------------------------- storage on this phone

function load(name) {
  try { return JSON.parse(localStorage.getItem(name)); } catch { return null; }
}

function save(name, value) {
  try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* full or refused: the page still works */ }
}

/** What Google computed (times, detours) is not kept: only coordinates, for 30 days, and open data. */
function saveTrip() {
  const { trip, destination, driving } = state, { line, lengthM, stops } = route();
  save("trip", {
    savedAt: Date.now(), destination, driving, line, lengthM, consumption: trip.consumption, end: trip.destination,
    stops: stops.map(({ detourSeconds, measured, ...open }) => open),
  });
}

function restoreTrip() {
  const kept = load("trip");
  if (!kept || Date.now() - kept.savedAt > KEEP_MS) { localStorage.removeItem("trip"); return false; }
  if (Date.now() - kept.savedAt > RESUME_MS) return false;
  state.destination = kept.destination;
  state.driving = Boolean(kept.driving);
  const stops = kept.stops.map((stop) => ({ ...stop, detourSeconds: 0, measured: false }));
  setTrip({
    id: null, calculatedAt: null, destination: kept.end, consumption: kept.consumption,
    routes: [{ name: "", lengthM: kept.lengthM, seconds: null, line: kept.line, profile: null, stops }],
  }, 0);
  state.approximate = true;
  return true;
}

// ---------------------------------------------------------------- server

class ApiError extends Error {
  constructor(kind, message) { super(message || kind); this.kind = kind; }
}

async function api(path, body) {
  const options = { redirect: "manual", signal: AbortSignal.timeout(60000) };
  if (body) Object.assign(options, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  let response;
  try { response = await fetch(path, options); } catch { throw new ApiError("offline"); }
  if (response.type === "opaqueredirect" || response.status === 401 || response.status === 403) throw new ApiError("session");
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new ApiError(data?.error ? "server" : "offline", data?.error);
  return data;
}

function explain(error) {
  if (error.kind === "offline") return "Pas de réseau, ou serveur injoignable.";
  if (error.kind === "session") return "Accès refusé : active le VPN de la maison, puis recharge la page.";
  return error.message;
}

// ---------------------------------------------------------------- position

function locate() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) { reject(new Error("Ce navigateur ne donne pas la position.")); return; }
    navigator.geolocation.getCurrentPosition(
      (found) => { onPosition(found); resolve(state.position); },
      (error) => reject(new Error(error.code === 1
        ? "Autorise la position pour cette page, ou choisis un lieu de départ."
        : "Position introuvable. Réessaie dehors, ou choisis un lieu de départ.")),
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 30000 },
    );
  });
}

let watch = null;
function follow() {
  if (watch !== null || !navigator.geolocation) return;
  watch = navigator.geolocation.watchPosition(onPosition, () => {}, { enableHighAccuracy: true, maximumAge: 5000 });
}

function onPosition({ coords, timestamp }) {
  if (coords.accuracy > 500) return;
  const before = state.position;
  const here = [coords.latitude, coords.longitude];
  state.position = {
    lat: here[0], lng: here[1], time: timestamp,
    heading: coords.speed > 5 && Number.isFinite(coords.heading) ? Math.round(coords.heading) % 360 : null,
  };
  const straight = before ? distance([before.lat, before.lng], here) : 0;
  let driven = straight > 25 ? straight : 0;
  if (state.driving && route()) {
    const place = project(route().drawn, here, state.alongM || null);
    state.offRoute = place.offsetM > OFF_ROUTE_M ? state.offRoute + 1 : 0;
    if (!state.offRoute) {
      const progress = place.alongM - state.alongM;
      // After a gap (tunnel, screen off), the route tells the distance better than a straight line
      if (driven && progress > driven && progress < driven * 2.5) driven = progress;
      state.alongM = place.alongM;
    }
  }
  if (driven || !before) {
    state.odometer.add(driven, timestamp);
    save("odometer", { meters: state.odometer.meters, log: state.odometer.log });
  } else if (before) {
    state.position = { ...state.position, lat: before.lat, lng: before.lng }; // standing still: ignore the GPS noise
  }
  if (map) map.drawMe(state.position);
  if (state.driving) moved(before ? 3000 - (Date.now() - state.drawnAt) : 0);
}

let waiting = null;
/** The phone gives a position every second: drawing every three is enough. */
function moved(delay) {
  waiting ??= setTimeout(() => { waiting = null; draw(); refreshIfNeeded(); }, Math.max(0, delay));
}

// ---------------------------------------------------------------- battery

const perHundred = () => consumption(state.readings, state.trip?.consumption ?? 29, Date.now());
const battery = () => batteryNow(state.readings, state.odometer.meters, perHundred(), Date.now());

function record(percent, time, source) {
  const next = addReading(state.readings, { percent, time, source, driven: state.odometer.at(time) });
  if (next === state.readings) return;
  state.readings = next;
  save("readings", next);
}

async function readBattery() {
  try {
    const found = await api("/api/battery");
    state.car.connected = found.connected;
    if (found.name) state.car.name = found.name;
    if (found.percent !== null) {
      const time = found.measuredAt ? Math.min(Date.parse(found.measuredAt), Date.now()) : null;
      state.car.last = { percent: found.percent, time };
      // Without the time of the measure, a value that has not changed is not a new reading
      const last = state.readings[state.readings.length - 1];
      if (time) record(found.percent, time, "car");
      else if (!last || last.percent !== found.percent) record(found.percent, Date.now(), "car");
    }
  } catch { /* the last value stays, with its age */ }
  draw();
}

const batteryDialog = $("battery-dialog");
$("battery-edit").addEventListener("click", () => {
  const level = battery(), { last } = state.car;
  $("battery-input").value = Math.round(level?.percent ?? 80);
  showBatteryInput();
  $("battery-from-car").hidden = !last?.time || level?.source !== "typed";
  if (last?.time) $("battery-from-car").textContent = `Valeur de la voiture : ${last.percent}\u00a0%`;
  batteryDialog.showModal();
});
function showBatteryInput() { $("battery-output").value = `${$("battery-input").value} %`; }
$("battery-input").addEventListener("input", showBatteryInput);
batteryDialog.addEventListener("close", () => {
  if (batteryDialog.returnValue === "save") record(Number($("battery-input").value), Date.now(), "typed");
  if (batteryDialog.returnValue === "car") {
    const { percent, time } = state.car.last;
    state.readings = preferCar(state.readings, { percent, time, source: "car", driven: state.odometer.at(time) });
    save("readings", state.readings);
  }
  batteryDialog.returnValue = "";
  draw();
});

// ---------------------------------------------------------------- trip

function setTrip(trip, chosen) {
  for (const r of trip.routes) r.drawn = makeLine(r.line, r.lengthM);
  state.trip = trip;
  state.route = chosen;
  state.approximate = false;
  state.offRoute = 0;
  state.alongM = state.driving && state.position && !trip.calculatedAt
    ? project(route().drawn, [state.position.lat, state.position.lng]).alongM : 0;
}

let round = 0; // an answer that comes after a newer question is dropped

async function calculate() {
  const mine = ++round;
  const { position, origin, destination, settings } = state;
  const trip = await api("/api/trip", {
    ...(origin ? { origin: { placeId: origin.id } }
      : { origin: { lat: position.lat, lng: position.lng }, heading: position.heading }),
    destination: { placeId: destination.id }, minPowerKw: settings.minPowerKw,
  });
  if (mine !== round) return;
  // On the road, or for a new filter: stay on the route already chosen
  const previous = state.trip && state.keepRoute ? route().drawn : null;
  const chosen = previous ? sameRoute(trip.routes.map((r) => makeLine(r.line, r.lengthM)), previous) : 0;
  setTrip(trip, chosen);
  state.problem = null;
  state.nextRefresh = Date.now() + REFRESH_MS;
  saveTrip();
  measure(); // the list is there already, with estimated detours
}

/** The exact detours of the route shown, then what there is around its chargers. */
async function measure() {
  const { trip } = state, index = state.route, shown = trip.routes[index];
  if (!trip.id || shown.measured) return;
  shown.measured = true;
  try {
    const { stops } = await api(`/api/trip/${trip.id}/${index}`, {});
    if (state.trip !== trip) return;
    shown.stops = stops;
    if (index === state.route) saveTrip();
    draw();
  } catch (error) {
    shown.measured = false;
    if (state.trip === trip && error.kind === "server") { state.problem = error.message; draw(); }
    return;
  }
  const { kept } = view();
  const ids = kept.filter((row) => !state.amenities.has(row.id)).map((row) => row.id).slice(0, 80);
  if (!ids.length) return;
  try {
    const { amenities } = await api(`/api/trip/${trip.id}/${index}/amenities`, { ids });
    for (const [id, found] of Object.entries(amenities)) state.amenities.set(id, found);
    draw();
  } catch { /* nice to have only */ }
}

let shownEnds = null;
const ends = () => `${state.origin?.id ?? "here"} ${state.destination?.id}`;

/** A new question from the person: another place, another filter. */
async function show(text, { keepRoute = false } = {}) {
  if (!state.destination) return;
  shownEnds = ends();
  state.busy = text;
  state.keepRoute = keepRoute;
  state.stop = null;
  draw();
  try {
    if (!state.origin) await locate();
    await calculate();
    fitted = null;
  } catch (error) {
    state.problem = error.kind ? explain(error) : error.message;
  }
  state.busy = null;
  draw();
}

async function refreshIfNeeded() {
  if (!state.driving || state.refreshing || !state.position || !state.destination || document.hidden) return;
  const now = Date.now();
  if (now < state.nextRefresh && !(state.offRoute >= 3 && now > state.nextRefresh - REFRESH_MS + 20000)) return;
  state.refreshing = true;
  state.keepRoute = true;
  try {
    await calculate();
  } catch (error) {
    state.problem = error.kind === "server" ? error.message : error.kind;
    state.nextRefresh = Date.now() + RETRY_MS;
    state.offRoute = 0;
  } finally {
    state.refreshing = false;
  }
  draw();
}

function leave() {
  if (state.origin) { state.origin = null; $("origin").value = ""; shownEnds = ends(); } // on the road, only the real position counts
  state.driving = true;
  state.nextRefresh = Math.min(state.nextRefresh, Date.now() + REFRESH_MS);
  saveTrip();
  follow();
  keepAwake();
  setTimeout(draw, 300);
}

// ---------------------------------------------------------------- what is worth showing

/** Everything the list and the map need, for the route chosen or another one. */
function view(index = state.route) {
  const r = state.trip.routes[index], { atStop, atEnd, maxDetourMin, chargeTo } = state.settings;
  const levels = { atStop, atEnd, most: chargeTo };
  const percent = battery()?.percent ?? null, per100 = perHundred();
  const alongM = index === state.route ? state.alongM : 0;
  const left = r.lengthM - alongM;
  const rows = upcoming(r, alongM, percent, per100, atStop);
  const { kept, hidden } = sortOut(rows, maxDetourMin);
  const marked = markCheapest(markExtraCharges(kept, left, percent, per100, levels));
  const groups = sortOut(marked, maxDetourMin);
  if (!groups.reachable.length && groups.later.length) groups.reachable.push({ ...groups.later.shift(), outOfReach: true });
  const plan = planCharges(marked, left, percent, per100, levels);
  const order = new Map((plan?.stops ?? []).map((stop, i) => [stop.id, { ...stop, number: i + 1 }]));
  return { ...groups, hidden, plan, order, left };
}

// ---------------------------------------------------------------- drawing

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  use.setAttribute("href", `#icon-${name}`);
  svg.setAttribute("aria-hidden", "true");
  svg.append(use);
  return svg;
}

const AMENITIES = [
  ["food", "food", "Restauration"], ["cafe", "cafe", "Café"], ["bakery", "cafe", "Boulangerie"], ["shop", "shop", "Magasin"],
  ["toilets", "toilets", "Toilettes"], ["playground", "playground", "Jeux pour enfants"], ["hotel", "hotel", "Hôtel"],
];
const euros = (price) => `${price.toFixed(2).replace(".", ",")} €`;
const clock = (time) => new Date(time).toLocaleTimeString("fr-CH", { hour: "2-digit", minute: "2-digit" });
const title = (row) => (row.name.toLowerCase() === row.network.toLowerCase() ? row.network : `${row.network}, ${row.name}`);
const plural = (count, one, many) => `${count} ${count > 1 ? many : one}`;

function kilometres(meters) {
  const km = meters / 1000;
  return km < 10 ? `${km.toFixed(1).replace(".", ",")} km` : `${Math.round(km)} km`;
}

function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")}`;
}

function age(ms) {
  const minutes = Math.round(ms / 60000);
  if (minutes < 1) return "à l’instant";
  if (minutes < 60) return `il y a ${minutes} min`;
  return minutes < 48 * 60 ? `il y a ${Math.round(minutes / 60)} h` : `il y a ${Math.round(minutes / 1440)} j`;
}

function access(row) {
  const minutes = Math.round(row.detourSeconds / 60);
  if (row.onServiceArea ? minutes <= 3 : minutes <= 1) return "sur la route";
  return `détour ${row.measured ? "" : "~"}+${minutes} min`;
}

function arrivalText(row) {
  if (row.arrival === null) return "?";
  return `${state.approximate || battery()?.estimated ? "~" : ""}${Math.max(0, Math.round(row.arrival))} %`;
}

const tilde = () => (state.approximate ? "~" : "");

function draw() {
  state.drawnAt = Date.now();
  const { settings, trip } = state;
  const level = battery();
  $("app").dataset.view = settings.view;
  for (const button of $("views").children) button.setAttribute("aria-pressed", String(button.dataset.view === settings.view));
  $("min-power").value = settings.minPowerKw;
  $("max-detour").value = settings.maxDetourMin;
  $("battery-value").textContent = level ? `${level.estimated ? "~" : ""}${Math.round(level.percent)} %` : "? %";
  $("battery-note").textContent = level ? (level.source === "car" ? "" : "saisi ") + age(level.ageMs).replace("il y a ", "") : "à saisir";
  $("battery-edit").setAttribute("aria-label", `Batterie ${$("battery-value").textContent}, corriger`);
  $("trip-title").textContent = state.destination?.name ?? "Où vas-tu ?";
  $("trip-note").textContent = tripNote();

  $("notice").hidden = state.problem === null;
  if (state.problem === "offline") $("notice").textContent = "Pas de réseau : la liste reste, les temps sont estimés.";
  else if (state.problem === "session") $("notice").textContent = explain({ kind: "session" });
  else if (state.problem) $("notice").textContent = state.problem;

  const found = trip ? view() : null;
  drawList(found);
  drawSheet(found);
  drawMap(found);
  drawSettings();
}

function tripNote() {
  if (state.busy) return state.busy;
  const { trip } = state;
  if (!trip) return "";
  const from = state.driving ? "En route" : state.origin ? `Depuis ${state.origin.name}` : "Depuis ta position";
  return trip.calculatedAt ? `${from} · trafic de ${clock(trip.calculatedAt)}` : `${from} · sans trafic`;
}

function drawList(found) {
  $("list-head").hidden = $("sources").hidden = !found;
  $("empty").hidden = Boolean(found?.reachable.length);
  $("empty").textContent = emptyText(found);
  if (!found) {
    $("stops").replaceChildren();
    $("later").hidden = $("hidden-stops").hidden = true;
    return;
  }
  for (const button of $("sorts").children) button.setAttribute("aria-pressed", String(button.dataset.sort === state.settings.sort));
  const sorted = state.settings.sort === "price" ? byPrice : (rows) => rows;
  $("list-count").textContent = found.reachable[0]?.outOfReach
    ? "Aucune borne atteignable" : plural(found.reachable.length, "borne atteignable", "bornes atteignables");
  $("stops").replaceChildren(...sorted(found.reachable).map((row) => line(row, found)));
  for (const [id, rows] of [["later", found.later], ["hidden-stops", found.hidden]]) {
    $(id).hidden = !rows.length;
    $(id).querySelector("small").textContent = plural(rows.length, "borne", "bornes");
    $(id).querySelector("ol").replaceChildren(...sorted(rows).map((row) => line(row, found)));
  }
}

function emptyText(found) {
  if (state.busy && !found) return state.busy;
  if (!found) return "Choisis une destination pour voir les bornes du trajet.";
  if (found.hidden.length) return "Toutes les bornes du trajet demandent un détour plus long.";
  return "Aucune borne connue sur ce trajet. Pour l’instant, l’app ne connaît que la France.";
}

function line(row, { order }) {
  const item = make("li"), button = make("button", null, row.id === state.stop ? "picked" : "");
  button.type = "button";
  const planned = order.get(row.id);
  const place = make("span"), name = make("strong", null, "name"), info = make("small", `${row.powerKw} kW · ${access(row)}`, "info");
  if (planned) name.append(make("span", planned.number, "planned"));
  name.append(title(row));
  if (row.extraCharges) info.append(row.extraCharges === Infinity ? " · trop tôt" : ` · +${plural(row.extraCharges, "recharge", "recharges")}`);
  const around = state.amenities.get(row.id) ?? {};
  for (const symbol of new Set(AMENITIES.filter(([kind]) => around[kind]).map(([, name]) => name))) info.append(icon(symbol));
  place.append(name, info);
  const when = make("span"), what = make("span");
  when.append(make("strong", tilde() + duration(row.seconds)), make("small", row.arrival !== null && row.arrival <= 1 ? "–" : arrivalText(row), row.low && row.arrival > 1 ? "low" : ""));
  what.append(make("strong", row.price === null ? "?" : euros(row.price), row.price === null ? "unknown" : row.cheapest ? "cheap" : ""), make("small", kilometres(row.meters)));
  button.append(place, when, what);
  button.addEventListener("click", () => pick(row.id));
  item.append(button);
  return item;
}

function pick(id) {
  state.stop = id;
  draw();
}

/** An address any navigation app of the phone can open; a computer gets Google Maps. */
function navigation(lat, lng, name) {
  if (!/Android/i.test(navigator.userAgent)) return `https://www.google.com/maps/dir/?api=1&destination=${lat},${lng}&travelmode=driving`;
  return `geo:0,0?q=${lat},${lng}(${encodeURIComponent(name)})`;
}

function drawSheet(found) {
  $("sheet").hidden = !found;
  if (!found) return;
  const { trip } = state;
  const row = [...found.reachable, ...found.later, ...found.hidden].find((r) => r.id === state.stop);
  $("stop-sheet").hidden = !row;
  $("trip-sheet").hidden = Boolean(row);
  if (row) { drawStop(row, found); return; }
  $("routes").replaceChildren(...trip.routes.map((r, index) => {
    const { plan } = index === state.route ? found : view(index);
    const button = make("button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(index === state.route));
    r.total = totalTime(r, plan, index === state.route ? state.alongM : 0);
    button.append(
      make("small", r.name ? `Par ${r.name.replaceAll("/", " / ")}` : "Trajet gardé"),
      make("strong", r.total + costText(plan)),
      make("small", planText(plan), "detail"),
    );
    button.addEventListener("click", () => choose(index));
    return button;
  }));
  const { lat, lng } = trip.destination;
  $("leave").href = navigation(lat, lng, state.destination.name);
  $("leave").hidden = state.driving;
}

/** Driving with today's traffic, detours and charging included. */
function totalTime(r, plan, alongM) {
  if (r.seconds === null) return kilometres(r.lengthM - alongM);
  return duration(r.seconds - secondsAt(r.profile, alongM) + (plan?.seconds ?? 0));
}

/** A stop without a known price must not make the route look cheap. */
function costText(plan) {
  if (!plan?.stops.length || plan.unknownPrices === plan.stops.length) return "";
  return ` · ${plan.unknownPrices ? "" : "~"}${Math.round(plan.cost)} €${plan.unknownPrices ? " + ?" : ""}`;
}

function planText(plan) {
  if (!battery()) return "Indique ta batterie";
  if (!plan) return "Pas assez de bornes connues";
  if (!plan.stops.length) return "Sans recharge";
  const charging = Math.round(plan.stops.reduce((sum, stop) => sum + stop.seconds, 0) / 60);
  const unknown = plan.unknownPrices ? `, ${plan.unknownPrices} sans prix` : "";
  return `${plural(plan.stops.length, "arrêt", "arrêts")}, ${charging} min${unknown}`;
}

function drawStop(row, { order }) {
  $("stop-name").textContent = title(row);
  $("stop-info").textContent = `${row.powerKw} kW · ${plural(row.points, "point", "points")} · ${access(row)}`;
  $("stop-time").textContent = tilde() + duration(row.seconds);
  $("stop-km").textContent = kilometres(row.meters);
  const beyond = row.arrival !== null && row.arrival <= 1;
  $("stop-arrival").textContent = beyond ? "–" : arrivalText(row);
  $("stop-arrival").className = row.low ? "low" : "";
  $("stop-arrival-note").textContent = beyond ? "hors d’atteinte" : row.low ? "trop juste" : "à l’arrivée";
  $("stop-price").textContent = row.price === null ? "?" : euros(row.price);
  $("stop-price").className = row.cheapest ? "cheap" : "";
  $("stop-price-note").textContent = row.price === null ? "prix inconnu"
    : (row.cheapest ? "le moins cher" : "le kWh") + (row.extraFees ? " + frais" : "");
  const planned = order.get(row.id);
  const from = planned?.number === 1 ? Math.round(row.arrival) : planned?.from; // the plan rounds down
  $("stop-plan").hidden = !planned && !row.extraCharges;
  if (planned) {
    const cost = planned.cost === null ? "" : `, environ ${Math.round(planned.cost)} €`;
    $("stop-plan").textContent = `Arrêt ${planned.number} conseillé : de ${from} à ${planned.to} %, ${Math.round(planned.seconds / 60)} min${cost}.`;
  } else if (row.extraCharges) {
    $("stop-plan").textContent = row.extraCharges === Infinity
      ? "S’arrêter seulement ici ne suffit pas pour atteindre la borne suivante."
      : `S’arrêter ici demande ${plural(row.extraCharges, "recharge", "recharges")} de plus sur le trajet.`;
  }
  const around = state.amenities.get(row.id);
  $("stop-amenities").replaceChildren(...(around ? AMENITIES.filter(([kind]) => around[kind]) : []).map(([kind, symbol, label]) => {
    const item = make("li");
    item.append(icon(symbol), make("span", around[kind].length ? around[kind].join(", ") : label));
    return item;
  }));
  if (around && !$("stop-amenities").children.length) $("stop-amenities").append(make("li", "Rien de connu à moins de 300 m."));
  const { lat, lng } = state.trip.destination;
  $("stop-go").href = navigation(row.lat, row.lng, title(row));
  $("stop-google").href = `https://www.google.com/maps/dir/?api=1&destination=${lat},${lng}&waypoints=${row.lat},${row.lng}&travelmode=driving`;
}

function choose(index) {
  if (index !== state.route) {
    state.route = index;
    state.alongM = 0;
    state.stop = null;
    if (state.driving && state.position) state.alongM = project(route().drawn, [state.position.lat, state.position.lng]).alongM;
    saveTrip();
    measure();
  }
  draw();
}

function drawSettings() {
  const { settings, car } = state, level = battery();
  const press = (box, name, value) => {
    for (const button of $(box).children) button.setAttribute("aria-pressed", String(button.dataset[name] === String(value)));
  };
  press("at-stop", "level", settings.atStop);
  press("at-end", "level", settings.atEnd);
  press("levels", "level", settings.chargeTo);
  press("themes", "themeChoice", isLight() ? "light" : "dark");
  $("car-name").textContent = car.name || "Ta voiture";
  $("car-badge").textContent = car.connected ? (car.last ? "Connectée" : "En attente") : "Non connectée";
  $("car-badge").classList.toggle("ok", Boolean(car.connected && car.last));
  $("car-text").textContent = level
    ? `${Math.round(level.percent)} %, ${level.source === "car" ? "lu" : "saisi"} ${age(level.ageMs)}` : "Batterie à saisir";
}

// ---------------------------------------------------------------- map

let map = null;
let fitted = null; // what the map was last framed on
const mapsKey = meta("maps-key").content;

function mapMissing(text) {
  $("map-missing").textContent = text;
  $("map-missing").hidden = false;
}

async function startMap() {
  if (!mapsKey) { mapMissing("La carte a besoin d’une clé Google. La liste marche sans."); return; }
  try {
    await loadGoogle(mapsKey);
    map = new TripMap($("map"), { route: choose, stop: pick, empty: () => { if (state.stop) pick(null); } }, !isLight());
    $("map-missing").hidden = true;
    fitted = null;
    if (state.position) map.drawMe(state.position);
    draw();
  } catch {
    mapMissing("Carte indisponible sans réseau.");
  }
}
window.addEventListener("map-refused", () => mapMissing("Google refuse la clé de la carte."));
window.addEventListener("online", () => { if (!map) startMap(); refreshIfNeeded(); });

function drawMap(found) {
  if (!map || !found || !(wide.matches || state.settings.view === "map")) return;
  const { trip } = state;
  map.drawRoutes(trip.routes.map((r) => ({
    points: r.line, name: r.name, label: r.total,
  })), state.route);
  map.drawEnds(state.driving ? null : route().line[0], [trip.destination.lat, trip.destination.lng]);
  map.drawStops([...found.reachable, ...found.later].map((row) => {
    const planned = found.order.get(row.id), price = row.price === null ? "?" : euros(row.price);
    const kind = [planned ? "planned" : row.cheapest ? "" : "quiet", row.id === state.stop ? "picked" : ""].join(" ").trim();
    return { id: row.id, lat: row.lat, lng: row.lng, kind, text: planned ? `${planned.number} · ${price}` : price, title: `${title(row)}, ${price}` };
  }));
  const frame = `${trip.id ?? "kept"}:${trip.destination.lat}`;
  if (fitted !== frame && !(state.driving && fitted)) {
    fitted = frame;
    const top = wide.matches ? 40 : $("app").querySelector(".top").offsetHeight + 24, bottom = wide.matches ? 40 : $("sheet").offsetHeight + 24;
    map.fit(trip.routes.flatMap((r) => r.line), { top, bottom, left: 40, right: 56 });
  }
}

// ---------------------------------------------------------------- places

let session = crypto.randomUUID();
let typing = null;
let asked = 0;
let field = "destination"; // the one being filled: both share the list of places found
const searchDialog = $("search-dialog");

let chosenNow = new Set(); // since the search was opened

function openSearch() {
  chosenNow = new Set();
  if (!searchDialog.open) searchDialog.showModal();
  $("destination").focus();
  $("destination").select();
}
$("search-open").addEventListener("click", openSearch);
$("search-close").addEventListener("click", () => searchDialog.close());

const typed = (name) => $(name).value.trim();
/** Text typed without choosing one of the places found. */
const undecided = (name) => Boolean(typed(name)) && typed(name) !== state[name]?.name;

for (const name of ["origin", "destination"]) {
  $(name).addEventListener("input", () => {
    field = name;
    clearTimeout(typing);
    asked++;
    const text = typed(name);
    if (text.length < 3) { showPlaces([]); return; }
    typing = setTimeout(() => search(text), 350);
  });
  // Coming back to a text that was left undecided: its places again
  $(name).addEventListener("focus", () => {
    if (field === name && $("places").children.length) return;
    field = name;
    showPlaces([]);
    if (undecided(name)) search(typed(name));
  });
}

$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const first = $("places").querySelector("button");
  if (first) first.click();
  else if (!typed("destination") || undecided("destination")) $("destination").focus();
  else if (undecided("origin")) $("origin").focus();
  else searchDialog.close();
});

/** Only what was chosen counts: the fields say it again, and the trip follows if it changed. */
searchDialog.addEventListener("close", () => {
  if (!typed("origin")) state.origin = null; // emptied: back to the current position
  for (const name of ["origin", "destination"]) $(name).value = state[name]?.name ?? "";
  asked++;
  showPlaces([]);
  searchProblem(null);
  if (!state.destination || ends() === shownEnds) return;
  state.driving = false;
  state.trip = null;
  state.problem = null;
  show("Calcul du trajet…");
});

function searchProblem(text) {
  $("search-error").hidden = !text;
  $("search-error").textContent = text || "";
}

async function search(text) {
  const number = ++asked;
  try {
    const near = state.position ? { lat: state.position.lat, lng: state.position.lng } : null;
    const { places } = await api("/api/places", { text, session, near });
    if (number !== asked) return;
    if (!places.length) searchProblem("Aucun lieu trouvé.");
    showPlaces(places);
  } catch (error) {
    if (number !== asked) return;
    showPlaces([]);
    searchProblem(explain(error));
  }
}

function showPlaces(places) {
  $("places-source").hidden = !places.length;
  $("places").replaceChildren(...places.map((place) => {
    const item = make("li"), button = make("button");
    button.type = "button";
    button.append(make("strong", place.name));
    if (place.detail) button.append(make("small", place.detail));
    button.addEventListener("click", () => take(place));
    item.append(button);
    return item;
  }));
}

function take(place) {
  const other = field === "origin" ? "destination" : "origin";
  state[field] = { id: place.id, name: place.name };
  asked++;
  session = crypto.randomUUID();
  $(field).value = place.name;
  showPlaces([]);
  searchProblem(null);
  // The destination shown may be that of the last trip: let the person change it
  chosenNow.add(field);
  if (undecided(other) || !chosenNow.has("destination")) {
    $(other).focus(); // finds its places again
    $(other).select();
    if (undecided(other)) searchProblem(other === "origin" ? "Choisis aussi le départ dans la liste." : "Choisis aussi l’arrivée dans la liste.");
    return;
  }
  searchDialog.close();
}

async function readShared() {
  if (!new URLSearchParams(location.search).has("shared")) return false;
  history.replaceState(null, "", "/");
  const cache = await caches.open("shared");
  const text = sharedPlace(await (await cache.match("/shared-text"))?.text());
  await cache.delete("/shared-text");
  if (!text) return false;
  openSearch();
  $("destination").value = text;
  search(text);
  return true;
}

// ---------------------------------------------------------------- controls

function set(name, value) {
  state.settings[name] = value;
  save("settings", state.settings);
}

function pressed(box, name, action) {
  $(box).addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (button) { action(button.dataset[name]); draw(); }
  });
}
pressed("views", "view", (value) => set("view", value));
pressed("sorts", "sort", (value) => set("sort", value));
pressed("at-stop", "level", (value) => set("atStop", Number(value)));
pressed("at-end", "level", (value) => set("atEnd", Number(value)));
pressed("levels", "level", (value) => set("chargeTo", Number(value)));
pressed("themes", "themeChoice", setTheme);
$("max-detour").addEventListener("change", (event) => { set("maxDetourMin", Number(event.target.value)); draw(); });
$("min-power").addEventListener("change", (event) => {
  set("minPowerKw", Number(event.target.value));
  if (state.trip) show("Nouvelles bornes…", { keepRoute: true });
});
$("stop-close").addEventListener("click", () => pick(null));
$("leave").addEventListener("click", leave);
$("stop-go").addEventListener("click", leave);
$("stop-google").addEventListener("click", leave);
$("settings-open").addEventListener("click", () => $("settings").showModal());
$("settings-close").addEventListener("click", () => $("settings").close());
wide.addEventListener("change", () => { fitted = null; draw(); });

function isLight() { return document.documentElement.dataset.theme === "light"; }

function setTheme(choice) {
  if (choice === "light") document.documentElement.dataset.theme = "light"; else delete document.documentElement.dataset.theme;
  const shared = meta("cookie-domain").content;
  const domain = shared && location.hostname.endsWith(`.${shared}`) ? `; Domain=${shared}` : "";
  const secure = location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `cc-theme=${choice}; Path=/; Max-Age=31536000; SameSite=Lax${domain}${secure}`;
  barColor();
  if (map) { map = null; $("map").replaceChildren(); startMap(); } // Google sets the colours once, at the start
}

function barColor() {
  meta("theme-color").content = getComputedStyle(document.documentElement).getPropertyValue("--cc-bg").trim();
}

let lock = null;
async function keepAwake() {
  if (!state.driving || document.hidden || (lock && !lock.released)) return;
  try { lock = await navigator.wakeLock?.request("screen"); } catch { /* low battery: the phone decides */ }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  keepAwake();
  readBattery();
  refreshIfNeeded();
});

// ---------------------------------------------------------------- start

barColor();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
if (!mapsKey && !load("settings")?.view) state.settings.view = "list";
const kept = restoreTrip();
if (kept) shownEnds = ends();
const shared = await readShared().catch(() => false);
startMap();
draw();
if (kept && !shared) {
  if (state.driving) { state.nextRefresh = 0; follow(); keepAwake(); } else show("Mise à jour…");
}
readBattery();
setInterval(() => { if (!document.hidden) readBattery(); }, BATTERY_MS);
setInterval(() => { if (state.driving && !document.hidden) { draw(); refreshIfNeeded(); } }, 15000);
