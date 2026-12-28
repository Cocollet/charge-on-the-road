import {
  LEAST, Odometer, addReading, afterPlan, aroundTime, batteryNow, byPrice, consumption, distance, inWeather, insteadOf, makeLine, markCheapest, markExtraCharges,
  planCharges, preferCar, project, sameRoute, secondsAt, sharedPlace, sortOut, upcoming, whyNoPlan,
} from "./engine.js";
import { TripMap, loadGoogle } from "./map.js";
import {
  access, age, availability, availabilityDetail, clock, difference, duration, feeTexts, kilometres, moment, money, percent,
  plural, reasonText, title,
} from "./text.js";

const REFRESH_MS = 5 * 60 * 1000;
const RETRY_MS = 45 * 1000;
const BATTERY_MS = 2 * 60 * 1000; // the server asks the car every ten minutes at most
const STATUS_MS = 5 * 60 * 1000;
const OFF_ROUTE_M = 300;
const AT_STOP_M = 500;
const AROUND_MS = 15.5 * 60000; // « in an hour »: a quarter of an hour more or less, as rounded on the screen
const AROUND = { from: -AROUND_MS, to: AROUND_MS };
const KEEP_MS = 30 * 24 * 3600 * 1000;
const RESUME_MS = 12 * 3600 * 1000;
const DEFAULTS = {
  minPowerKw: 150, maxDetourMin: 5, atStop: 15, atEnd: 15, chargeTo: 100, roadView: "list", sort: "time", followCar: true,
  around: [], withStops: false,
};
const HOME = "Maison";
const NO_OPTIONS = { departure: null, startWith: null, arriveWith: null };

const $ = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`);
const wide = matchMedia("(min-width: 900px)");

const state = {
  settings: { ...DEFAULTS, ...load("settings") },
  destination: null, // {id, name}
  origin: null, // place typed as departure; null = current position
  home: load("home"), // {id, name}: on this device only
  options: { ...NO_OPTIONS }, // for this trip: departure in ms, battery percents; null = now, as in the settings
  mine: { add: [], skip: [] }, // ids of the stops asked for and refused, against the plan advised
  done: [], // stops where the car was charged
  trip: null, // {id, calculatedAt, destination, consumption, routes: [{name, cities, lengthM, seconds, line, profile, stops, drawn}]}
  route: 0,
  target: null, // id of the charger the navigation app was sent to, else it goes to the destination
  finding: false, // looking for a charger by name
  unfolded: false, // on a phone: the stops of the route chosen, under it
  stopAt: null, // when the person wants to stop, in ms
  stopIn: "", // the choice made for it, in minutes
  window: null, // {from, to}: what the list shows around that time, in ms
  stop: null, // id of the charger opened
  place: null, // number of the stop of the plan it could replace: the arrows go through these chargers only
  tour: [], // their ids, settled when the first one is opened: an exact detour read on the way takes none out
  find: "",
  status: new Map(), // free points, by charger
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

const openedAt = Date.now();
const route = () => state.trip?.routes[state.route] ?? null;

// ---------------------------------------------------------------- storage on this phone

function load(name) {
  try { return JSON.parse(localStorage.getItem(name)); } catch { return null; }
}

function save(name, value) {
  try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* full or refused: the page still works */ }
}

/** What Google computed (times, detours, names) is not kept: only coordinates, for 30 days, and open data. */
function saveTrip() {
  const { trip, destination, origin, driving, options, mine, done, target } = state;
  if (!trip) return;
  save("trip", {
    savedAt: Date.now(), destination, origin, driving, options, mine, done, target, route: state.route,
    consumption: trip.consumption, celsius: trip.celsius, end: trip.destination,
    routes: trip.routes.map(({ line, lengthM, cities, stops }) => ({
      line, lengthM, cities, stops: stops.map(({ detourSeconds, measured, ...open }) => open),
    })),
  });
}

function restoreTrip() {
  const kept = load("trip");
  if (!kept?.routes || Date.now() - kept.savedAt > KEEP_MS) { localStorage.removeItem("trip"); return false; }
  if (Date.now() - kept.savedAt > RESUME_MS) return false;
  state.destination = kept.destination;
  state.origin = kept.origin;
  state.driving = Boolean(kept.driving);
  Object.assign(state, { options: kept.options, mine: kept.mine, done: kept.done, target: kept.target ?? null });
  setTrip({
    id: null, calculatedAt: null, destination: kept.end, consumption: kept.consumption, celsius: kept.celsius,
    routes: kept.routes.map((r) => ({
      ...r, name: "", seconds: null, profile: null,
      stops: r.stops.map((stop) => ({ ...stop, detourSeconds: stop.estimateSeconds, measured: false })),
    })),
  }, kept.route);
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
      (found) => {
        onPosition(found);
        // A computer only knows roughly where it is: enough to look at a trip
        const { latitude: lat, longitude: lng } = found.coords;
        state.position ??= { lat, lng, heading: null, time: found.timestamp };
        resolve(state.position);
      },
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

/** `source`: "car", "typed", or "charge" when the driver says that a charge is done. */
function record(level, time, source) {
  const next = addReading(state.readings, { percent: level, time, source, driven: state.odometer.at(time) });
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
      const last = state.readings[state.readings.length - 1];
      if (!state.settings.followCar) { /* the level typed stays */ }
      else if (time && last?.source === "typed") followCar();
      else if (time) record(found.percent, time, "car");
      // Without the time of the measure, a value that has not changed is not a new reading
      else if (!last || last.percent !== found.percent) record(found.percent, Date.now(), "car");
    }
  } catch { /* the last value stays, with its age */ }
  draw();
}

/** Back to the level the car gave last. */
function followCar() {
  const { last } = state.car;
  if (!last) return;
  const time = last.time ?? Date.now();
  state.readings = preferCar(state.readings, { percent: last.percent, time, source: "car", driven: state.odometer.at(time) });
  save("readings", state.readings);
}

const batteryDialog = $("battery-dialog");
const carLevel = () => (state.car.last ? batteryNow([{ ...state.car.last, time: state.car.last.time ?? Date.now(), source: "car", driven: state.odometer.at(state.car.last.time ?? Date.now()) }], state.odometer.meters, perHundred(), Date.now()) : null);

let following = false; // in the dialog: the level is the car's
function showBatteryInput() {
  const { car } = state, real = carLevel();
  if (following) $("battery-input").value = Math.round(real.percent);
  $("battery-output").value = percent($("battery-input").value);
  $("battery-source").textContent = following ? `${car.name || "Voiture"}, ${car.last.time ? age(Date.now() - car.last.time) : "heure inconnue"}` : "Saisi à la main";
  mark($("battery-now"), $("battery-input"), real?.percent ?? null, following);
}
$("battery-edit").addEventListener("click", () => {
  following = Boolean(state.car.last) && state.settings.followCar;
  $("battery-input").value = Math.round(battery()?.percent ?? 80);
  showBatteryInput();
  batteryDialog.showModal();
});
slider("battery-input", () => ({ following, value: $("battery-input").value }), (to) => {
  following = to.following ?? false;
  $("battery-input").value = to.value ?? to;
  showBatteryInput();
});
$("battery-now").addEventListener("click", () => { following = true; showBatteryInput(); });
batteryDialog.addEventListener("close", () => {
  if (batteryDialog.returnValue === "save") {
    if (state.car.last) set("followCar", following);
    state.options.startWith = null; // the level set here is the one that counts
    if (following) followCar(); else record(Number($("battery-input").value), Date.now(), "typed");
  }
  batteryDialog.returnValue = "";
  draw();
});

/** The real level, as a mark on a slider. `reached`: the slider is on it, only the origin is left to tell. */
function mark(button, slider, level, reached) {
  button.hidden = level === null;
  if (level === null) return;
  button.style.setProperty("--at", (Math.max(level, Number(slider.min)) - slider.min) / (slider.max - slider.min));
  button.classList.toggle("reached", reached);
  button.lastElementChild.textContent = percent(level);
  button.setAttribute("aria-label", `Batterie réelle, ${percent(level)}`);
}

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
  const { position, origin, destination, settings } = state, departure = leaving();
  const trip = await api("/api/trip", {
    ...(origin && !(state.driving && position) ? { origin: { placeId: origin.id } }
      : { origin: { lat: position.lat, lng: position.lng }, heading: position.heading }),
    destination: { placeId: destination.id }, minPowerKw: settings.minPowerKw,
    departure: departure ? new Date(departure).toISOString() : null,
  });
  if (mine !== round) return;
  // On the road, or for a new filter: stay on the route already chosen. But once the navigation has taken
  // another way, to avoid a jam for instance, the best route from here is the one it follows
  const previous = state.trip && state.keepRoute && state.offRoute < 3 ? route().drawn : null;
  const chosen = previous ? sameRoute(trip.routes.map((r) => makeLine(r.line, r.lengthM)), previous) : 0;
  setTrip(trip, chosen);
  state.problem = null;
  state.nextRefresh = Date.now() + REFRESH_MS;
  saveTrip();
  lookAround();
  readStatus();
  measure(); // the list is there already, with estimated detours
}

/** The exact detours, only for the chargers that matter: each one is a paid request. The plan may change
    with them, hence a few turns. Then what there is around. */
async function measure(ids = null) {
  const { trip } = state, index = state.route, shown = trip.routes[index];
  if (!trip.id) return;
  shown.asked ??= new Set();
  for (let turn = 0; turn < 4 && !trip.limited; turn++) {
    const found = view(index);
    const useful = ids ?? (turn ? [] : byPrice(found.reachable).slice(0, 25).map((row) => row.id));
    const measured = new Set(shown.stops.filter((stop) => stop.measured).map((stop) => stop.id));
    const wanted = [...new Set([...found.order.keys(), ...useful])].filter((id) => !measured.has(id) && !shown.asked.has(id)).slice(0, 60);
    if (!wanted.length) break;
    for (const id of wanted) shown.asked.add(id);
    try {
      const { detours, problem } = await api(`/api/trip/${trip.id}/${index}`, { ids: wanted });
      for (const stop of shown.stops) if (stop.id in detours) Object.assign(stop, { detourSeconds: detours[stop.id], measured: true });
      if (problem) trip.limited = problem;
    } catch (error) {
      for (const id of wanted) shown.asked.delete(id);
      if (error.kind === "server") trip.limited = error.message;
      break;
    }
    if (state.trip !== trip) return;
    draw();
  }
  lookAround();
}

const looking = new Set(); // chargers whose surroundings are being asked for
const missed = new Map(); // those that got no answer, and when: not asked again at once
const MISSED_MS = 2 * 60 * 1000;

/** What there is around every charger of the trip, on all its routes: read at once, before a filter needs it.
    An answer never changes a list already open. */
async function lookAround() {
  const around = [...new Set(state.trip.routes.flatMap((r) => r.stops.map((stop) => stop.id)))]
    .filter((id) => !state.amenities.has(id) && !looking.has(id) && Date.now() - (missed.get(id) ?? 0) > MISSED_MS);
  for (const id of around) looking.add(id);
  for (let i = 0; i < around.length; i += 80) {
    const ids = around.slice(i, i + 80);
    try {
      const { amenities } = await api("/api/amenities", { ids });
      for (const [id, found] of Object.entries(amenities)) state.amenities.set(id, found);
    } catch { /* nice to have only */ }
    for (const id of ids) { looking.delete(id); if (state.amenities.has(id)) missed.delete(id); else missed.set(id, Date.now()); }
    draw();
  }
}

/** What the person looks for, as groups: one of each is enough. A meal or a coffee is the same need. */
const lookedFor = () => {
  const eat = ["food", "cafe"].filter((symbol) => state.settings.around.includes(symbol));
  return [eat, ...state.settings.around.filter((symbol) => !eat.includes(symbol)).map((symbol) => [symbol])].filter((group) => group.length);
};
const unknown = (row) => !state.amenities.has(row.id);
/** Without an answer, a charger stays, and says so: hidden, it would only seem to be missing. */
const suits = (row) => unknown(row) || lookedFor().every((group) => AMENITIES.some(([kind, of]) => group.includes(of) && state.amenities.get(row.id)?.[kind]));
/** The same in words: « Restauration, café ou boulangerie + toilettes ». */
const lookedForText = () => lookedFor().map((group) => group.map((symbol) => AROUND_CHOICES.find(([of]) => of === symbol)[1].toLowerCase()).join(", ")).join(" + ")
  .replace(/^./, (letter) => letter.toUpperCase());

/** Free points: for the stops planned first, then the others in the order they are met. */
async function readStatus() {
  if (!state.trip || leaving() || document.hidden) return;
  state.statusAt = Date.now();
  const found = view();
  const ids = [...new Set([...found.order.keys(), ...found.reachable, ...found.later].map((row) => row.id ?? row))].slice(0, 80);
  if (!ids.length) return;
  try {
    const { status } = await api("/api/status", { ids, minPowerKw: state.settings.minPowerKw });
    for (const id of ids) if (status[id]) state.status.set(id, status[id]); else state.status.delete(id);
    draw();
  } catch { /* the list says how many points there are */ }
}

let shownEnds = null;
const ends = () => `${state.origin?.id ?? "here"} ${state.destination?.id} ${state.options.departure}`;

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
  if (!state.driving || state.refreshing || !state.destination || document.hidden) return;
  const now = Date.now();
  // No position after a while, as on a computer: from the departure typed, if any
  if (!state.position && !(state.origin && now - openedAt > 8000)) return;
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

/** `stops`: those given to the navigation, which the plan then keeps. */
function leave(stops = []) {
  if (stops.length) state.mine.add = [...new Set([...state.mine.add, ...stops.map((row) => row.id)])];
  // On the road, only the real position, time and battery count
  if (state.origin || state.options.departure) state.nextRefresh = 0;
  Object.assign(state.options, { departure: null, startWith: null });
  shownEnds = ends();
  state.driving = true;
  state.nextRefresh = Math.min(state.nextRefresh, Date.now() + REFRESH_MS);
  saveTrip();
  follow();
  keepAwake();
  setTimeout(draw, 300);
}

function finish() {
  state.driving = false;
  Object.assign(state, { done: [], target: null, stop: null, stopAt: null, mine: { add: [], skip: [] } });
  if (watch !== null) { navigator.geolocation.clearWatch(watch); watch = null; }
  lock?.release?.().catch(() => {});
  saveTrip();
  draw();
  if (state.alongM > 2000) show("Mise à jour…", { keepRoute: true });
}

/** The next stop that the car is at, if any. */
function stopHere(found) {
  const id = found.plan?.stops[0]?.id, row = found.rows.find((r) => r.id === id), { position } = state;
  return state.driving && row && position && distance([position.lat, position.lng], [row.lat, row.lng]) < AT_STOP_M ? row : null;
}

let halt = null; // {id, since}: the stop where the car is
/** Once the car leaves a stop after a while, it has been charged there. */
function watchStops(found) {
  const row = stopHere(found);
  if (row) { if (halt?.id !== row.id) halt = { id: row.id, since: Date.now() }; return; }
  if (!halt) return;
  const { id, since } = halt, last = state.readings[state.readings.length - 1];
  halt = null;
  if (!state.driving || Date.now() - since < 10 * 60000) return;
  state.done.push(id);
  state.mine.add = state.mine.add.filter((other) => other !== id);
  // The car says it better, when it was read during the charge
  if (!last || last.time < since + 5 * 60000) record(state.settings.chargeTo, Date.now(), "charge");
  saveTrip();
}

// ---------------------------------------------------------------- what is worth showing

/** The departure chosen, or null for now. */
const leaving = () => (!state.driving && state.options.departure > Date.now() ? state.options.departure : null);
/** Battery at the start of what is shown. */
const startLevel = () => (state.driving ? null : state.options.startWith) ?? battery()?.percent ?? null;
const atArrival = () => state.options.arriveWith ?? state.settings.atEnd;

/** Metres driven on a route, or null when the car is no longer on it. */
function progress(index) {
  if (index === state.route) return state.alongM;
  if (!state.driving || !state.position) return 0;
  const place = project(state.trip.routes[index].drawn, [state.position.lat, state.position.lng]);
  return place.offsetM < 1000 ? place.alongM : null;
}

/** Everything the list and the map need, for the route chosen or another one. */
function view(index = state.route, mine = state.mine) {
  const r = state.trip.routes[index], { atStop, maxDetourMin, chargeTo } = state.settings;
  const levels = { atStop, atEnd: atArrival(), most: chargeTo };
  const level = startLevel(), per100 = perHundred(), start = leaving() ?? Date.now();
  const alongM = progress(index) ?? 0;
  const left = r.lengthM - alongM;
  const ahead = upcoming(r, alongM, level, per100, atStop, start).filter((row) => !state.done.includes(row.id));
  const all = ahead.map((row) => {
    const status = leaving() ? null : state.status.get(row.id);
    return { ...row, status, down: Boolean(status && status.down && !status.free && !status.busy && !status.unknown) };
  });
  // The person's own choices win over the longest detour
  const usable = (row) => mine.add.includes(row.id)
    || (row.detourSeconds <= maxDetourMin * 60 + 30 && !row.down && !mine.skip.includes(row.id));
  const compute = (rows) => planCharges(rows.filter(usable), left, level, per100, { ...levels, required: mine.add }, inWeather(state.trip.celsius));
  let plan = compute(all), rows = afterPlan(all, plan, per100, start);
  if (plan?.stops.length > 1) { // the hours spent charging change the prices further on
    plan = compute(rows);
    rows = afterPlan(all, plan, per100, start);
  }
  const order = new Map((plan?.stops ?? []).map((stop, i) => [stop.id, { ...stop, number: i + 1 }]));
  // Nobody charges a battery that is nearly full: such a charger is only noise, unless asked for by name
  const tooFull = (row) => !state.stopAt && !order.has(row.id) && row.id !== state.stop && ((row.low ? row.recharged : row.arrival) ?? 0) > chargeTo - 20;
  const useless = rows.filter(tooFull);
  let { kept, hidden } = sortOut(rows.filter((row) => !useless.includes(row)), maxDetourMin);
  let { reachable, later } = sortOut(markExtraCharges(kept, left, level, per100, levels), maxDetourMin);
  const every = [...reachable, ...later, ...hidden, ...useless];
  const suited = (list) => list.filter((row) => row.id === state.stop || suits(row));
  [reachable, later, hidden] = [reachable, later, hidden].map(suited);
  let around = null;
  if (state.stopAt) { // only the chargers met about then, whatever the order of the list
    const off = (row) => start + row.seconds * 1000 - state.stopAt;
    const all = [...reachable, ...later].filter((row) => !row.low || row.tight || row.recharged > atStop).sort((a, b) => a.seconds - b.seconds);
    around = aroundTime(all.map(off), state.window);
    const inside = (row) => row.id === state.stop || (off(row) >= around.from && off(row) <= around.to);
    [reachable, later, hidden] = [all.filter(inside), [], hidden.filter(inside)];
  } else { // when it has to be: not on a battery still half full, nor where it costs one more charge
    const right = reachable.filter((row) => order.has(row.id) || row.id === state.stop || (!row.extraCharges && (row.arrival ?? 0) <= 50));
    if (right.length) reachable = right;
  }
  reachable = markCheapest(reachable);
  const why = plan || level === null ? null
    : mine.add.length && planCharges(all.filter((row) => usable(row) && !mine.add.includes(row.id)), left, level, per100, levels) ? { kind: "mine" }
      : whyNoPlan(all.filter(usable), left, level, per100, levels);
  const seconds = r.seconds === null ? null : r.seconds - secondsAt(r.profile, alongM); // driving only, without the stops
  /** The other choices for one stop of the plan, as they are met after the stops before it only. */
  const instead = (number, ids = null) => {
    if (!plan?.stops[number - 1]) return [];
    const met = afterPlan(all, { stops: plan.stops.slice(0, number - 1) }, per100, start)
      .filter((row) => (ids ? ids.includes(row.id) : order.has(row.id) || row.id === state.stop || (row.detourSeconds <= maxDetourMin * 60 + 30 && suits(row))));
    if (ids) return met.map((row) => ({ ...row, instead: number }));
    return insteadOf(number, met, plan, left, level, per100, levels)
      .filter((row) => order.has(row.id) || (row.recharged ?? row.arrival) <= chargeTo - 20).map((row) => ({ ...row, instead: number }));
  };
  return { rows: every, useless, kept, reachable, later, hidden, around, plan, why, order, instead, left, seconds, start };
}

/** What touching « Ajouter » would do for a charger that is not in the plan. */
function proposal(id, found) {
  const { add, skip } = state.mine, before = found.plan;
  const attempt = (kept) => {
    const mine = { add: [...kept, id], skip: skip.filter((other) => other !== id) };
    const after = view(state.route, mine);
    return { mine, ...after };
  };
  const added = attempt(add);
  if (!before) return added.plan ? { kind: "add", mine: added.mine, plan: added.plan } : { kind: "none" };
  // In place of the closest stop, the others staying as they are
  const { meters } = found.rows.find((row) => row.id === id), ids = before.stops.map((stop) => stop.id);
  const far = (stop) => (stop === before.stops[state.place - 1] ? -1 : Math.abs(stop.meters - meters));
  for (const stop of [...before.stops].sort((a, b) => far(a) - far(b))) {
    const after = attempt([...new Set([...add, ...ids])].filter((other) => other !== stop.id));
    if (after.plan && !worse(after.plan, before)) return { kind: "replace", number: ids.indexOf(stop.id) + 1, mine: after.mine, plan: after.plan };
  }
  const replaces = (after) => after.order.get(id)?.number ?? 0;
  if (added.plan && !worse(added.plan, before)) return { kind: "replace", number: replaces(added), mine: added.mine, plan: added.plan };
  // Another stop asked for earlier may be the one to give up
  for (const other of add) {
    const after = attempt(add.filter((kept) => kept !== other));
    if (after.plan && !worse(after.plan, before)) return { kind: "replace", number: replaces(after), mine: after.mine, plan: after.plan };
  }
  return added.plan && !(added.plan.short && !before.short) ? { kind: "add", mine: added.mine, plan: added.plan } : { kind: "none" };
}

const worse = (plan, before) => plan.stops.length > before.stops.length || (plan.short && !before.short);

function change(mine) {
  state.mine = mine;
  saveTrip();
  draw();
  measure();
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
const AROUND_CHOICES = [
  ["food", "Restauration"], ["cafe", "Café ou boulangerie"], ["shop", "Magasin"], ["toilets", "Toilettes"],
  ["playground", "Jeux pour enfants"], ["hotel", "Hôtel"],
];
const tilde = () => (state.approximate ? "~" : "");

/** Replaces only what changed: a button is not rebuilt under the finger, the list does not jump. */
function sync(parent, wanted) {
  wanted.forEach((node, i) => {
    const old = parent.children[i];
    if (!old) parent.append(node); else if (old.outerHTML !== node.outerHTML) old.replaceWith(node);
  });
  while (parent.children.length > wanted.length) parent.lastElementChild.remove();
}

/** What a phone shows: "map" or "list". */
const screen = () => (state.finding ? "list" : state.driving ? state.settings.roadView : "map");

function draw() {
  if (renewed()) return;
  state.drawnAt = Date.now();
  const { settings, trip } = state;
  if (state.stopAt && Date.now() > state.stopAt + AROUND_MS) state.stopAt = null; // gone by
  const level = battery();
  // Two screens: choosing the trip, on the map; then choosing a charger, on the road
  const mode = !trip ? "none" : state.driving ? "road" : "plan", shown = screen();
  Object.assign($("app").dataset, { mode, view: shown });
  $("app").classList.toggle("finding", state.finding);
  $("views").hidden = mode !== "road";
  $("find-trip").hidden = mode !== "plan";
  for (const button of $("views").children) button.setAttribute("aria-pressed", String(button.dataset.view === shown));
  $("min-power").value = settings.minPowerKw;
  const looked = AROUND_CHOICES.filter(([symbol]) => settings.around.includes(symbol));
  sync($("around-open"), (looked.length ? looked : [["cafe"]]).map(([symbol]) => icon(symbol)));
  $("around-open").classList.toggle("on", looked.length > 0);
  $("around-open").setAttribute("aria-label", `Commodités : ${lookedForText() || "toutes les bornes"}`);
  $("around-text").textContent = lookedForText() || "Toutes les bornes";
  $("max-detour").value = settings.maxDetourMin;
  // Always the level that the plan starts from
  const planned = state.driving ? null : state.options.startWith;
  $("battery-value").textContent = planned !== null ? percent(planned) : level ? `${level.estimated ? "~" : ""}${percent(level.percent)}` : "? %";
  $("battery-icon").setAttribute("href", planned === null && level?.source === "car" ? "#icon-car" : "#icon-hand");
  $("battery-note").textContent = planned !== null ? "au départ" : level ? age(level.ageMs).replace("il y a ", "") : "à saisir";
  $("battery-edit").setAttribute("aria-label", `Batterie ${$("battery-value").textContent}, ${planned !== null ? "au départ" : level?.source === "car" ? "donnée par la voiture" : "saisie"}, modifier`);
  $("trip-title").textContent = state.destination?.name ?? "Où vas-tu ?";
  $("trip-note").textContent = tripNote();

  $("notice").hidden = state.problem === null;
  if (state.problem === "offline") $("notice").textContent = "Pas de réseau : la liste reste, les temps sont estimés.";
  else if (state.problem === "session") $("notice").textContent = explain({ kind: "session" });
  else if (state.problem) $("notice").textContent = state.problem;

  let found = trip ? view() : null;
  if (found) { const { done } = state, before = done.length; watchStops(found); if (done.length !== before) found = view(); }
  const next = state.driving && found ? found.rows.find((row) => row.id === found.plan?.stops[0]?.id) : null;
  if (next?.status && state.problem === null && next.seconds < 45 * 60 && availability(next, next.status).bad) {
    $("notice").hidden = false;
    $("notice").textContent = `${title(next)} : plus aucun point libre en ce moment.`;
  } else if (next && state.problem === null && trip.celsius < 15 && next.seconds < 30 * 60 && next.seconds > 5 * 60) {
    // No command for it in the API of the car
    $("notice").hidden = false;
    $("notice").textContent = `Recharge dans ${duration(next.seconds)} : lance le préchauffage de la batterie sur l’écran de la voiture.`;
  }
  drawList(found);
  drawSheet(found);
  drawMap(found);
  drawSettings();
  drawOptions(found);
}

function tripNote() {
  if (state.busy) return state.busy;
  const { trip } = state;
  if (!trip) return "";
  if (state.driving) return trip.calculatedAt ? `En route · trafic ${clock(Date.parse(trip.calculatedAt))}` : "En route · sans trafic";
  const from = !state.origin ? "De ta position" : state.origin.name === HOME ? "De la maison" : `De ${state.origin.name}`;
  const when = leaving() ? moment(leaving()) : trip.calculatedAt ? `trafic ${clock(Date.parse(trip.calculatedAt))}` : "sans trafic";
  return `${from} · ${when}`;
}

function drawList(found) {
  $("list-head").hidden = $("sources").hidden = !found;
  const results = found && state.finding && (state.find.trim().length > 1 || !state.driving) ? findAlong(state.find) : null;
  const alone = found && !results && !found.reachable.length, none = !results && found?.around?.empty;
  $("empty").hidden = Boolean(found) && !alone && !none && !(results && !results.length);
  $("earlier").hidden = Boolean(results) || !found?.around?.earlier;
  $("further").hidden = Boolean(results) || !found?.around?.further;
  $("empty").textContent = results ? (state.find.trim().length > 1 ? "Aucune borne de ce nom sur le trajet." : "") : emptyText(found);
  $("detour-note").hidden = !found || !state.trip.limited || Boolean(results);
  $("detour-note").textContent = `${state.trip?.limited ?? ""} Les détours avec ~ sont estimés.`;
  if (!found) {
    $("stops").replaceChildren();
    $("later").hidden = $("hidden-stops").hidden = true;
    return;
  }
  drawStopIn(results);
  for (const button of $("sorts").children) button.setAttribute("aria-pressed", String(button.dataset.sort === state.settings.sort));
  if (results) {
    $("list-count").textContent = results.length ? plural(results.length, "borne trouvée", "bornes trouvées") : "";
    sync($("stops"), results.map(resultLine));
    $("later").hidden = $("hidden-stops").hidden = true;
    return;
  }
  const sorted = state.settings.sort === "price" ? byPrice : (rows) => rows;
  sync($("stops"), sorted(found.reachable).map((row) => line(row, found)));
  $("later").querySelector("summary span").textContent = found.reachable.length ? "Après une recharge" : "Plus loin, ou trop juste";
  for (const [id, rows] of [["later", found.later], ["hidden-stops", found.hidden]]) {
    $(id).hidden = !rows.length;
    $(id).querySelector("small").textContent = plural(rows.length, "borne", "bornes");
    sync($(id).querySelector("ol"), sorted(rows).map((row) => line(row, found)));
  }
  // Nothing within reach: show at least what comes next
  if (alone && !$("later").dataset.opened) { $("later").open = true; $("later").dataset.opened = "yes"; }
  if (!alone && $("later").dataset.opened) { $("later").open = false; delete $("later").dataset.opened; }
}

/** « Arrêt quand il faut », or a delay that shrinks as the car goes on. */
function drawStopIn(results) {
  const { stopAt, stopIn } = state, select = $("stop-in");
  select.hidden = Boolean(results);
  $("list-count").hidden = !results;
  const choice = (minutes) => {
    const seconds = String(minutes) === stopIn && stopAt ? Math.max(60, (stopAt - Date.now()) / 1000) : minutes * 60;
    return Object.assign(make("option", `Arrêt dans ${duration(seconds).replace(/\u00a000$/, "")}`), { value: minutes });
  };
  sync(select, [Object.assign(make("option", "Arrêt quand il faut"), { value: "" }), ...[15, 30, 45, 60, 90, 120, 150, 180].map(choice)]);
  select.value = stopAt ? stopIn : "";
}

function emptyText(found) {
  if (state.busy && !found) return state.busy;
  if (!found) return "Choisis une destination pour voir les bornes du trajet.";
  const looked = state.settings.around.length > 0;
  const which = looked ? "Aucune borne avec ces commodités" : "Aucune borne";
  if (found.around?.empty) return `${which} à cette heure-là${found.reachable.length ? ". Les plus proches :" : ", ni avant ni après."}`;
  if (looked && !found.later.length && found.kept.length) return `${which} sur ce trajet.`;
  if (!found.later.length && found.useless.length) return `Aucune borne utile pour l’instant : la batterie sera encore au-dessus de ${percent(state.settings.chargeTo - 20)}.`;
  if (!found.later.length) return found.hidden.length ? "Toutes les bornes du trajet demandent un détour plus long." : "Aucune borne connue sur ce trajet.";
  const text = found.why ? reasonText(found.why, state.driving) : `Aucune borne avec ${percent(state.settings.atStop)} à l’arrivée`;
  return `${text}.`;
}

const simple = (text) => text.toLowerCase().normalize("NFD").replace(/[^a-z0-9 ]+/g, "");

/** Chargers of every route by name, town or network, each once. */
function findAlong(text) {
  const words = simple(text).split(" ").filter(Boolean), results = new Map();
  if (text.trim().length < 2) return [];
  const order = [state.route, ...state.trip.routes.keys()].filter((index, i, all) => all.indexOf(index) === i);
  for (const index of order) {
    for (const stop of state.trip.routes[index].stops) {
      const content = simple(`${stop.network} ${stop.name} ${stop.town}`);
      if (!words.every((word) => content.includes(word))) continue;
      if (results.has(stop.id)) results.get(stop.id).routes.push(index); else results.set(stop.id, { stop, routes: [index] });
    }
  }
  return [...results.values()].slice(0, 60);
}

function resultLine({ stop, routes }) {
  const item = make("li"), button = make("button", null, "head");
  button.type = "button";
  const names = routes.length === state.trip.routes.length ? "" : ` · ${routes.map((index) => routeName(state.trip.routes[index])).join(" ; ")}`;
  button.append(make("strong", stop.network, "name"), make("span", stop.name, "place"), make("span", `à ${kilometres(stop.alongM)} du départ · ${stop.powerKw} kW${names}`, "info"));
  const index = routes[0], { id } = stop;
  button.addEventListener("click", () => {
    look(false);
    state.stop = null;
    choose(index);
    pick(id);
  });
  item.append(button);
  return item;
}

/** One charger: a line to touch, and all there is to know when it is open. */
function line(row, found) {
  const item = make("li", null, row.id === state.stop ? "open" : ""), button = make("button", null, "head");
  item.dataset.stop = row.id;
  button.type = "button";
  button.setAttribute("aria-expanded", String(row.id === state.stop));
  button.append(...summary(row, found));
  const { id } = row;
  button.addEventListener("click", () => pick(id));
  item.append(button);
  if (row.id === state.stop) item.append(detail(row, found));
  return item;
}

function summary(row, { order }) {
  const planned = order.get(row.id), name = make("strong", null, "name");
  if (planned) name.append(make("span", planned.number, "planned"));
  name.append(row.network);
  const when = make("strong", tilde() + duration(row.seconds), "when");
  const level = arrival(row, planned), left = make("span", level.text, `level ${level.kind}`);
  const price = make("strong", row.local === null ? "?" : money(row.local, row.currency), `price ${row.local === null ? "unknown" : row.cheapest ? "cheap" : ""}`);
  const info = make("span", `${row.powerKw} kW · `, "info"), free = availability(row, row.status);
  info.append(make("span", free.text, free.bad ? "bad" : ""), ` · ${access(row)}`);
  if (row.extraCharges) info.append(make("span", row.extraCharges === Infinity ? "trop tôt" : `+${plural(row.extraCharges, "recharge", "recharges")}`, "extra"));
  // The battery is then the one left after charging at an earlier stop of the plan
  const charged = chargedAt(row, order);
  if (charged) info.append(make("span", `si recharge à l’arrêt ${charged.number}`, "charged"));
  const around = state.amenities.get(row.id) ?? {}, icons = make("span", null, "icons");
  for (const symbol of new Set(AMENITIES.filter(([kind]) => around[kind]).map(([, symbol]) => symbol))) icons.append(icon(symbol));
  if (icons.children.length) info.append(icons);
  if (state.settings.around.length && unknown(row)) info.append(make("span", "commodités inconnues", "charged"));
  const place = row.name === row.network ? row.town : row.name;
  return [name, when, left, price, ...(place ? [make("span", place, "place")] : []), info];
}

/** The last stop of the plan before a charger that is out of reach without it. */
const chargedAt = (row, order) => (row.low && row.recharged > 0 ? [...order.values()].findLast((stop) => stop.meters < row.meters && stop.number < (row.instead ?? Infinity)) : null);

/** Battery on arrival: now if the car can get there, else after the charges of the plan. */
function arrival(row, planned) {
  const about = state.approximate || (startLevel() === battery()?.percent && battery()?.estimated) ? "~" : "";
  if (row.arrival === null) return { text: "?", kind: "" };
  if (planned?.number > 1) return { text: percent(planned.from), kind: "" };
  if (!row.low) return { text: about + percent(row.arrival), kind: "" };
  if (row.recharged > 0) return { text: percent(row.recharged), kind: row.recharged < state.settings.atStop ? "low" : "after" };
  return row.arrival > 1 ? { text: about + percent(row.arrival), kind: "low" } : { text: "–", kind: "after" };
}

/** What to do with a charger: change the plan before leaving, go there on the road. */
function action(row, text, mine) {
  const { id } = row;
  if (text && !state.driving) {
    const button = make("button", text, "button secondary");
    button.type = "button";
    button.addEventListener("click", () => { state.stop = null; change(mine); });
    return button;
  }
  const link = Object.assign(make("a", "Y aller", "button primary"), { href: APPS.google(row, true), target: "_blank", rel: "noopener" });
  link.addEventListener("click", (event) => leadTo(event, row, true, () => {
    if (!state.driving) return;
    state.target = id;
    state.stop = null;
    if (mine) change(mine); else { saveTrip(); draw(); }
  }));
  return link;
}

function detail(row, found) {
  const box = make("div", null, "detail"), planned = found.order.get(row.id), { id } = row;
  const say = (text, className) => { if (text) box.append(make("p", text, className)); };
  const after = row.wait ? ", recharges comprises" : "";
  say(`À ${kilometres(row.meters)}, arrivée ${leaving() ? moment(found.start + (row.seconds + row.wait) * 1000) : `vers ${clock(found.start + (row.seconds + row.wait) * 1000)}`}${after}.`);
  const charged = chargedAt(row, found.order);
  const reached = row.recharged ?? row.arrival;
  if (!planned && row.low && reached >= LEAST && reached < state.settings.atStop) say(`Juste : ${percent(reached)} à l’arrivée, sous les ${percent(state.settings.atStop)} à garder.`, "bad");
  if (charged) say(`${percent(planned ? planned.from : row.recharged)} à l’arrivée, en repartant de l’arrêt ${charged.number} à ${percent(charged.to)}, ${kilometres(row.meters - charged.meters)} plus tôt.`);
  if (row.status) say(`${availabilityDetail(row.status)}.`, availability(row, row.status).bad ? "bad" : "");
  if (row.local === null) say("Prix inconnu.");
  else say(`${money(row.local, row.currency)} le kWh à cette heure-là${row.currency === "EUR" ? "" : `, environ ${money(row.price)}`}.`);
  if (row.local !== null) for (const text of feeTexts(row)) say(`${text[0].toUpperCase()}${text.slice(1)}.`);

  let text = "", mine = null;
  if (planned) {
    const cost = planned.cost === null ? "" : `, environ ${Math.round(planned.cost)} €`;
    say(`Arrêt ${planned.number} : de ${percent(planned.number === 1 ? row.arrival : planned.from)} à ${percent(planned.to)}, ${duration(planned.seconds)}${cost}.`, "plan-note");
    text = "Retirer cet arrêt";
    if (!state.driving) mine = { add: state.mine.add.filter((other) => other !== id), skip: [...state.mine.skip, id] };
  } else {
    const offer = proposal(id, found);
    mine = offer.mine ?? null;
    if (offer.kind === "none") say("S’arrêter ici ne permet pas d’atteindre la suite avec les bornes connues.", "plan-note");
    if (offer.kind === "replace") {
      say(`Par rapport au plan : ${difference(offer.plan, found.plan)}.`, "plan-note");
      text = offer.number ? `Remplacer l’arrêt ${offer.number} par celui-ci` : "Choisir cet arrêt";
    }
    if (offer.kind === "add") {
      const more = found.plan ? offer.plan.stops.length - found.plan.stops.length : 0;
      if (more > 0) say(`${plural(more, "recharge", "recharges")} de plus que le plan : ${difference(offer.plan, found.plan)}.`, "plan-note more");
      text = "Ajouter cet arrêt";
    }
  }

  const around = state.amenities.get(row.id);
  if (around) {
    const list = make("ul", null, "amenities");
    for (const [kind, symbol, label] of AMENITIES.filter(([kind]) => around[kind])) {
      const item = make("li");
      item.append(icon(symbol), make("span", around[kind].length ? around[kind].join(", ") : label));
      list.append(item);
    }
    if (!list.children.length) list.append(make("li", "Rien de connu à moins de 300 m."));
    box.append(list);
  }
  box.append(action(row, text, mine));
  return box;
}

/** Opens a charger under its name, or closes it. What was touched stays where it is; the list only moves
    when the end of the charger would be hidden. */
function pick(id, stepping = false) {
  const opening = id !== state.stop, list = $("list");
  const find = () => list.querySelector(`[data-stop="${CSS.escape(id)}"]`), top = () => find()?.getBoundingClientRect().top ?? 0;
  const before = top();
  state.stop = opening ? id : null;
  if (!stepping) startTour();
  draw();
  if (opening) measure([id]);
  if (opening && map && !$("stop-sheet").hidden) map.reveal(id, framing());
  const item = find();
  if (!item || !list.offsetHeight) return;
  const group = item.closest("details");
  if (opening && group) group.open = true;
  if (before) list.scrollTop += top() - before;
  if (!opening) return;
  const box = list.getBoundingClientRect(), head = box.top + $("list-head").offsetHeight, { top: start, bottom: end } = item.getBoundingClientRect();
  if (start < head) list.scrollBy({ top: start - head, behavior: "smooth" });
  else if (end > box.bottom) list.scrollBy({ top: Math.min(end - box.bottom, start - head), behavior: "smooth" });
}

/** The links each app documents: the neutral one of Android only shows a point, or nothing at all.
    `start`: guide at once; else Google Maps shows its routes first, to pick the one wanted.
    `stops`: on the way, for Google Maps only. Waze takes a single place. */
const APPS = {
  waze: ({ lat, lng }) => `https://waze.com/ul?ll=${lat},${lng}&navigate=yes`,
  google: ({ lat, lng }, start, stops = []) => `https://www.google.com/maps/dir/?api=1&destination=${lat},${lng}&travelmode=driving${start ? "&dir_action=navigate" : ""}${stops.length ? `&waypoints=${encodeURIComponent(stops.map((stop) => `${stop.lat},${stop.lng}`).join("|"))}` : ""}`,
};

/** A link that leads somewhere: asks which app on a phone, opens Google Maps on a computer. `then` runs once
    an app has been opened, with the stops given to it. `stops`: those of the plan, on demand. */
function leadTo(event, place, start, then, stops = []) {
  if (!/Android/i.test(navigator.userAgent)) { setTimeout(() => then([]), 300); return; }
  event.preventDefault();
  const prepare = () => {
    const given = $("with-stops").checked ? stops : [];
    $("open-waze").href = APPS.waze(given[0] ?? place);
    $("open-waze").textContent = given.length ? "Waze, jusqu’à l’arrêt 1" : "Waze";
    $("open-google").href = APPS.google(place, start, given);
    for (const app of Object.keys(APPS)) {
      $(`open-${app}`).onclick = () => setTimeout(() => {
        $("nav-dialog").close();
        if (app === "waze" && given.length) state.target = given[0].id;
        then(given);
      }, 300);
    }
  };
  $("with-stops-line").hidden = !stops.length;
  $("with-stops").checked = stops.length > 0 && state.settings.withStops;
  $("with-stops").onchange = () => { set("withStops", $("with-stops").checked); prepare(); };
  prepare();
  $("nav-dialog").showModal();
}

const routeName = (r) => (r.cities ? `Par ${r.cities}` : r.name ? `Par ${r.name.replaceAll("/", " / ")}` : "Trajet direct");

function drawSheet(found) {
  $("sheet").hidden = !found || state.finding;
  if (!found) return;
  const { trip } = state;
  const inList = state.driving && (wide.matches || screen() === "list");
  const row = inList ? null : [...choices(found), ...found.rows].find((r) => r.id === state.stop);
  $("stop-sheet").hidden = !row;
  $("trip-sheet").hidden = Boolean(row) || state.driving;
  $("road-sheet").hidden = Boolean(row) || !state.driving;
  const seen = trip.routes.map((r, index) => (index === state.route ? found : view(index)));
  trip.routes.forEach((r, index) => { r.total = seen[index].seconds === null ? kilometres(seen[index].left) : duration(seen[index].seconds); });
  if (row) {
    const head = make("div", null, "head");
    head.append(...summary(row, found));
    sync($("stop-card"), [head, detail(row, found)]);
    const along = choices(found), at = along.findIndex((r) => r.id === row.id);
    $("stop-place").textContent = `${state.place ? `Arrêt ${state.place} · b` : "B"}orne ${at + 1} sur ${along.length}`;
    for (const [id, step] of [["stop-previous", -1], ["stop-next", 1]]) $(id).disabled = !along[at + step];
    return;
  }

  const { plan, why } = found;
  if (state.driving) {
    // Sent to a charger: the way back to the trip, until the car has gone past
    $("resume").hidden = !found.rows.some((r) => r.id === state.target);
    $("resume").textContent = `Repartir vers ${state.destination.name}`;
    $("resume").href = APPS.google(trip.destination, true);
    $("road-left").textContent = [route().total, found.seconds !== null && kilometres(found.left)].filter(Boolean).join(" · ");
    $("road-end").textContent = [planText(plan, why), endText(plan)].filter(Boolean).join(" · ");
    return;
  }
  sync($("routes"), trip.routes.map((r, index) => routeLine(r, index, seen[index])));
  sync($("plan-stops"), [
    ...(wide.matches || state.unfolded ? plan?.stops ?? [] : []).map((stop) => planLine(found.rows.find((r) => r.id === stop.id), found)),
    ...(changedHere().length ? [backToAdvice()] : []),
  ]);
  // Without a plan, the reason is written just above
  const short = !plan && startLevel() !== null;
  $("leave").textContent = short ? "Partir quand même" : "Partir";
  $("leave").className = `button ${short ? "secondary" : "primary"}`;
  // The destination alone: the navigation stays free to avoid the jams
  $("leave").href = APPS.google(trip.destination, false);
}

/** The person's own choices, on the route shown. */
const changedHere = () => {
  const here = new Set(route().stops.map((stop) => stop.id));
  return [...state.mine.add, ...state.mine.skip].filter((id) => here.has(id));
};

function backToAdvice() {
  const item = make("li"), button = make("button", "Revenir aux arrêts conseillés", "link");
  button.type = "button";
  button.addEventListener("click", () => {
    const gone = new Set(changedHere()), keep = (ids) => ids.filter((id) => !gone.has(id));
    change({ add: keep(state.mine.add), skip: keep(state.mine.skip) });
  });
  item.append(button);
  return item;
}

/** One stop of the trip chosen, in a line. */
function planLine(row, { order }) {
  const item = make("li"), button = make("button"), planned = order.get(row.id), { id } = row;
  button.type = "button";
  button.append(
    make("span", planned.number, "planned"), make("span", title({ ...row, name: row.name.split(",")[0] }), "name"),
    make("span", arrival(row, planned).text), make("span", row.local === null ? "?" : money(row.local, row.currency)),
  );
  button.addEventListener("click", () => pick(id));
  item.append(button);
  return item;
}

const endText = (plan) => (plan ? `${percent(plan.arrival)} ${plan.short ? "au plus " : ""}à l’arrivée` : "");

function routeLine(r, index, { plan, why, left, seconds }) {
  const button = make("button"), chosen = index === state.route;
  button.type = "button";
  button.setAttribute("aria-pressed", String(chosen));
  button.append(
    make("strong", routeName(r), "name"), make("strong", seconds === null ? "" : duration(seconds), "time"),
    make("small", [kilometres(left), planText(plan, why)].join(" · "), "plan"), make("small", endText(plan), "end"),
  );
  // On a phone the map needs the room: one line for the others, the stops of this one on demand
  if (!wide.matches && !chosen) button.insertBefore(make("small", plan?.stops.length ? costText(plan) : "", "cost"), button.children[1]);
  const folds = !wide.matches && chosen && plan?.stops.length;
  if (folds) { button.setAttribute("aria-expanded", String(state.unfolded)); button.append(icon("chevron")); }
  button.addEventListener("click", () => {
    if (folds) { state.unfolded = !state.unfolded; draw(); } else choose(index);
  });
  return button;
}

function planText(plan, why) {
  if (startLevel() === null) return "indique ta batterie";
  if (!plan) return reasonText(why, state.driving).replace(/^./, (letter) => letter.toLowerCase());
  if (!plan.stops.length) return "sans recharge";
  return `${plural(plan.stops.length, "arrêt", "arrêts")} · ${costText(plan)}`;
}

/** A stop without a known price must not make the route look cheap. */
function costText(plan) {
  if (plan.unknownPrices === plan.stops.length) return "prix inconnu";
  return `${plan.unknownPrices ? "" : "~"}${Math.round(plan.cost)} €${plan.unknownPrices ? " + ?" : ""}`;
}

const HALF_HOUR = 30 * 60000;
const midnight = (days = 0) => { const day = new Date(); day.setHours(0, 0, 0, 0); day.setDate(day.getDate() + days); return day; };

/** « Maintenant », or a day and an hour. */
function drawDeparture() {
  const { departure } = state.options, days = $("departure-day"), times = $("departure-time");
  const choice = (value, text) => { const option = make("option", text); option.value = value; return option; };
  const name = (i) => ["Aujourd’hui", "Demain"][i] ?? midnight(i).toLocaleDateString("fr-CH", { weekday: "long", day: "numeric", month: "short" });
  const over = midnight(1) - Date.now() <= HALF_HOUR ? 1 : 0; // nothing left to choose today
  sync(days, [choice("", "Maintenant"), ...Array.from({ length: 14 }, (_, i) => choice(String(midnight(i + over).getTime()), name(i + over)))]);
  times.hidden = departure === null;
  if (departure === null) { days.value = ""; return; }
  const day = new Date(departure).setHours(0, 0, 0, 0);
  days.value = String(day);
  // Hours of the clock, not a number of minutes: right on the days when the time changes
  const slots = Array.from({ length: 48 }, (_, i) => new Date(day).setHours(0, i * 30)).filter((time) => time > Date.now());
  sync(times, slots.map((time) => choice(String(time), clock(time))));
  times.value = String(departure);
}

/** The options of the trip, and what they lead to when a trip is known. */
function drawOptions(found) {
  const { options } = state;
  drawDeparture();
  const level = options.startWith ?? battery()?.percent, real = realLevel(), slider = $("start-with");
  if (options.startWith === null && document.activeElement !== slider) slider.step = 1;
  slider.value = level ?? 80;
  $("start-with-value").value = level === undefined ? "?" : percent(level);
  mark($("start-now"), slider, real, options.startWith === null && real !== null && Math.abs(level - real) < 1);
  $("start-now-icon").setAttribute("href", state.car.last ? "#icon-car" : "#icon-hand");
  $("arrive-with").value = atArrival();
  $("arrive-with-value").value = percent(atArrival());
  // Only for the trip already worked out: another one may be chosen in this dialog
  const wrong = found && ends() === shownEnds && startLevel() !== null && (!found.plan || found.plan.short); // otherwise, nothing to add
  const text = wrong ? `${state.destination.name}, ${routeName(route()).toLowerCase().startsWith("par") ? `par ${routeName(route()).slice(4)}` : "trajet choisi"} : ${planText(found.plan, found.why)}${found.plan ? `, ${percent(found.plan.arrival)}${found.plan.short ? " au plus" : ""} à l’arrivée` : ""}.` : "";
  for (const id of ["plan-check", "settings-check"]) { $(id).hidden = !text; $(id).textContent = text; }
}

/** All the routes, framed as the first time: nothing moves from one route to the other. */
function overview() {
  closer = false;
  map?.fit(state.trip.routes.flatMap((r) => r.line), room);
}

function choose(index) {
  if (index !== state.route) {
    state.route = index;
    state.unfolded = false;
    state.alongM = 0;
    state.stop = null;
    if (state.driving && state.position) state.alongM = project(route().drawn, [state.position.lat, state.position.lng]).alongM;
    saveTrip();
    readStatus();
    measure();
  }
  draw();
  if (!state.driving && !state.stop && fitted) overview();
}

function drawSettings() {
  const { settings, car } = state, level = battery();
  const press = (box, name, value) => {
    for (const button of $(box).children) button.setAttribute("aria-pressed", String(button.dataset[name] === String(value)));
  };
  for (const [id, name] of [["at-stop", "atStop"], ["at-end", "atEnd"], ["charge-to", "chargeTo"]]) {
    $(id).value = settings[name];
    $(`${id}-value`).value = percent(settings[name]);
  }
  $("home-name").textContent = state.home?.name ?? "Pas encore choisie : touche la maison dans la recherche.";
  $("home-forget").hidden = !state.home;
  press("themes", "themeChoice", isLight() ? "light" : "dark");
  $("car-name").textContent = car.name || "Ta voiture";
  $("car-badge").textContent = car.connected ? (car.last ? "Connectée" : "En attente") : "Non connectée";
  $("car-badge").classList.toggle("ok", Boolean(car.connected && car.last));
  $("car-text").textContent = level
    ? `${percent(level.percent)}, ${level.source === "car" ? "lu" : "saisi"} ${age(level.ageMs)}` : "Batterie à saisir";
}

// ---------------------------------------------------------------- map

let map = null;
let fitted = null; // what the map was last framed on
let room = null; // what the bar and the sheet left of it then
let closer = false; // the map went close to a charger by itself
const mapsKey = meta("maps-key").content;

function mapMissing(text) {
  $("map-missing").textContent = text;
  $("map-missing").hidden = false;
}

async function startMap() {
  if (!mapsKey) { mapMissing("La carte a besoin d’une clé Google. La liste marche sans."); return; }
  try {
    await loadGoogle(mapsKey);
    map = new TripMap($("map"), { route: choose, stop: (id) => { if (id !== state.stop) pick(id); }, empty: () => { if (state.stop) pick(state.stop); } }, !isLight());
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

/** The chargers on the map, in the order they are met: those of the list, the plan, and the one opened. */
const onMap = (found) => {
  const listed = new Set([...found.reachable, ...found.later].map((row) => row.id));
  return [...found.reachable, ...found.later, ...found.rows.filter((row) => !listed.has(row.id) && ((state.stop && state.tour.includes(row.id)) || row.id === state.stop || found.order.has(row.id)))]
    .sort((a, b) => a.meters - b.meters);
};

/** Those that the arrows go through, in the order they are met. */
function choices(found) {
  if (!state.tour.includes(state.stop)) return onMap(found);
  const met = new Map((state.place ? found.instead(state.place, state.tour) : []).map((row) => [row.id, row]));
  return found.rows.filter((row) => state.tour.includes(row.id)).map((row) => met.get(row.id) ?? row).sort((a, b) => a.meters - b.meters);
}

/** Settles them, for the charger opened: the other choices for the same stop, else all those of the map.
    `place`: the stop that was being chosen, kept when a filter changes. */
function startTour(place = null) {
  Object.assign(state, { place: null, tour: [] });
  if (!state.stop) return;
  const found = view();
  state.place = place && found.instead(place).some((row) => row.id === state.stop) ? place : placeOf(state.stop, found);
  state.tour = (state.place ? found.instead(state.place) : onMap(found)).map((row) => row.id);
}

/** The stop of the plan that a charger is, or could replace: the closest one. */
function placeOf(id, found) {
  const stops = found.plan?.stops ?? [], row = found.rows.find((r) => r.id === id);
  if (!row) return null;
  return found.order.get(id)?.number ?? stops.map((stop, i) => ({ number: i + 1, far: Math.abs(stop.meters - row.meters) }))
    .sort((a, b) => a.far - b.far).find(({ number }) => found.instead(number).some((r) => r.id === id))?.number ?? null;
}

/** What the bar and the sheet leave of the map. */
const framing = () => ({
  top: wide.matches ? 40 : $("app").querySelector(".top").offsetHeight + 24, bottom: wide.matches ? 40 : $("sheet").offsetHeight + 24,
  left: 40, right: 56,
});

function drawMap(found) {
  if (!map || !found || !(wide.matches || screen() === "map")) return;
  const { trip } = state;
  map.drawRoutes(trip.routes.map((r) => ({
    points: r.line, name: routeName(r), label: r.total,
  })), state.route);
  map.drawEnds(state.driving ? null : route().line[0], [trip.destination.lat, trip.destination.lng]);
  map.drawStops(onMap(found).map((row) => {
    const planned = found.order.get(row.id), price = row.local === null ? "?" : money(row.local, row.currency);
    const kind = [planned ? "planned" : row.cheapest ? "" : "quiet", row.id === state.stop ? "picked" : ""].join(" ").trim();
    const text = [planned?.number, row.id === state.stop && row.network, price].filter(Boolean).join(" · ");
    return { id: row.id, lat: row.lat, lng: row.lng, kind, text, title: `${title(row)}, ${price}` };
  }));
  const frame = `${trip.id ?? "kept"}:${trip.destination.lat}`;
  if (fitted !== frame && !state.stop && !(state.driving && fitted)) {
    fitted = frame;
    room = framing();
    overview();
  } else if (closer && !state.stop) overview();
}

// ---------------------------------------------------------------- places

const HERE = { id: null, name: "Ta position actuelle" };
let naming = null; // the field where the address of the home is being typed
let session = crypto.randomUUID();
let typing = null;
let asked = 0;
let field = "destination"; // the one being filled: both share the list of places found
const searchDialog = $("search-dialog");

let before = null; // what the search started from: leaving it without « Voir le trajet » changes nothing

function openSearch() {
  before = { origin: state.origin, destination: state.destination, options: { ...state.options } };
  searchDialog.returnValue = "";
  drawOptions(state.trip ? view() : null);
  if (!searchDialog.open) searchDialog.showModal();
  drawGo();
  $("destination").focus();
  $("destination").select();
}
$("search-open").addEventListener("click", openSearch);
$("search-close").addEventListener("click", () => searchDialog.close());

const typed = (name) => $(name).value.trim();
/** Offered for an empty departure, before anything is typed. */
const suggested = () => (field === "origin" && (!typed("origin") || state.origin) ? [HERE] : []);
/** Text typed without choosing one of the places found. */
const undecided = (name) => Boolean(typed(name)) && typed(name) !== state[name]?.name;

for (const name of ["origin", "destination"]) {
  $(name).addEventListener("input", () => {
    field = name;
    clearTimeout(typing);
    asked++;
    drawGo();
    const text = typed(name);
    if (text.length < 3) { showPlaces(suggested()); return; }
    typing = setTimeout(() => search(text), 350);
  });
  // Coming back to a text that was left undecided: its places again
  $(name).addEventListener("focus", () => {
    if (naming !== name) nameHome(null);
    if (field === name && $("places").children.length) return;
    field = name;
    showPlaces(suggested());
    if (undecided(name)) search(typed(name));
  });
}

for (const button of searchDialog.querySelectorAll("[data-home]")) {
  button.addEventListener("click", () => {
    const name = button.dataset.home, other = name === "origin" ? "destination" : "origin";
    field = name;
    if (!state.home) { nameHome(name); return; }
    if (state[other]?.id === state.home.id) { state[other] = null; $(other).value = ""; } // the other way round
    take({ id: state.home.id, name: HOME });
  });
}

/** The first time: the next place chosen in this field is the home. */
function nameHome(name) {
  naming = name;
  if (name) { state[name] = null; $(name).value = ""; }
  drawGo();
  if (!name) return;
  $(name).focus();
  showPlaces([]);
}
$("home-forget").addEventListener("click", () => { state.home = null; localStorage.removeItem("home"); draw(); });

$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const first = $("places").querySelector("button");
  if (first && undecided(field)) first.click();
  else if (!typed("destination") || undecided("destination")) $("destination").focus();
  else if (undecided("origin")) $("origin").focus();
  else searchDialog.close("go");
});

/** Only what was chosen counts: the fields say it again, and the trip follows if it changed. */
searchDialog.addEventListener("close", () => {
  if (searchDialog.returnValue !== "go") Object.assign(state, before);
  else if (!typed("origin")) state.origin = null; // emptied: back to the current position
  for (const name of ["origin", "destination"]) $(name).value = state[name]?.name ?? "";
  asked++;
  naming = null;
  showPlaces([]);
  searchProblem(null);
  if (state.options.departure && state.options.departure < Date.now()) state.options.departure = null;
  if (!state.destination || ends() === shownEnds) { saveTrip(); draw(); return; }
  state.driving = false;
  state.stopAt = null;
  state.trip = null;
  Object.assign(state, { mine: { add: [], skip: [] }, done: [], target: null });
  look(false);
  state.problem = null;
  show("Calcul du trajet…");
});

const HOME_ADDRESS = "Adresse de la maison";
let refused = false; // the browser does not give the position
navigator.permissions?.query({ name: "geolocation" }).then((permission) => {
  const read = () => { refused = permission.state === "denied"; drawGo(); };
  permission.addEventListener("change", read);
  read();
}).catch(() => {});

/** Both ends have to be known. An empty departure is the current position, when the browser gives it. */
function drawGo() {
  const { origin, destination } = state;
  $("search-go").disabled = !destination || !typed("destination") || undecided("destination") || undecided("origin")
    || (refused && !(origin && typed("origin")));
  $("origin").placeholder = naming === "origin" ? HOME_ADDRESS : refused ? "Choisis un lieu de départ" : HERE.name;
  $("destination").placeholder = naming === "destination" ? HOME_ADDRESS : "Où vas-tu ?";
}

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
  $("places-source").hidden = !places.some((place) => place.id);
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

/** Chosen, but nothing starts yet: the departure, the time and the battery can still be set. */
function take(place) {
  if (naming === field && place.id) {
    state.home = { id: place.id, name: [place.name, place.detail].filter(Boolean).join(", ") };
    save("home", state.home);
    place = { id: place.id, name: HOME };
  }
  naming = null;
  state[field] = place.id ? { id: place.id, name: place.name } : null;
  asked++;
  session = crypto.randomUUID();
  $(field).value = state[field]?.name ?? "";
  showPlaces([]);
  searchProblem(null);
  drawGo();
  const other = field === "origin" ? "destination" : "origin";
  if (undecided(other) || !typed("destination")) {
    $(other).focus(); // finds its places again
    $(other).select();
    if (undecided(other)) searchProblem(other === "origin" ? "Choisis aussi le départ dans la liste." : "Choisis aussi l’arrivée dans la liste.");
  } else document.activeElement.blur(); // the keyboard would hide the rest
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
  if (state.trip && state.stop) startTour(state.place);
}

/** A finger that scrolls the page from a slider moves it first: the browser then cancels the touch, and what was
    there comes back. */
function slider(id, read, write) {
  let kept;
  $(id).addEventListener("pointerdown", () => { kept = read(); });
  $(id).addEventListener("input", () => write(Number($(id).value)));
  $(id).addEventListener("pointercancel", () => write(kept));
}

function pressed(box, name, action) {
  $(box).addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (button) { action(button.dataset[name]); draw(); }
  });
}
pressed("views", "view", (value) => { set("roadView", value); state.finding = false; $("find").hidden = true; });
pressed("sorts", "sort", (value) => set("sort", value));
for (const [id, name] of [["at-stop", "atStop"], ["at-end", "atEnd"], ["charge-to", "chargeTo"]]) {
  slider(id, () => state.settings[name], (value) => { set(name, value); draw(); });
}
for (const [id, name] of [["start-with", "startWith"], ["arrive-with", "arriveWith"]]) {
  slider(id, () => state.options[name], (value) => { state.options[name] = value; draw(); });
}
/** Back to the real level: the car's when it is known, whatever was typed before. */
function startNow() {
  state.options.startWith = null;
  if (state.car.last) { set("followCar", true); followCar(); }
  draw();
}
const realLevel = () => (carLevel() ?? battery())?.percent ?? null;
$("start-now").addEventListener("click", startNow);
$("start-with").addEventListener("change", () => {
  const real = realLevel(), { startWith } = state.options;
  if (real !== null && startWith !== null && Math.abs(startWith - real) <= 2.5) startNow(); // left on the mark
});
// The exact level of the car while untouched, then steps of 5 %
for (const type of ["pointerdown", "keydown"]) $("start-with").addEventListener(type, () => { $("start-with").step = 5; });
pressed("themes", "themeChoice", setTheme);
$("departure-day").addEventListener("change", ({ target }) => {
  const { departure } = state.options, day = Number(target.value);
  if (!day) state.options.departure = null;
  else {
    // The hour already chosen, else eight in the morning; for today, not before the next half hour
    const hour = departure === null ? new Date(day).setHours(8) : new Date(day).setHours(new Date(departure).getHours(), new Date(departure).getMinutes());
    state.options.departure = Math.max(hour, Math.ceil((Date.now() + 60000) / HALF_HOUR) * HALF_HOUR);
  }
  draw();
});
$("departure-time").addEventListener("change", ({ target }) => { state.options.departure = Number(target.value); draw(); });
$("stop-in").addEventListener("change", ({ target }) => {
  Object.assign(state, { stopIn: target.value, stopAt: target.value ? Date.now() + Number(target.value) * 60000 : null, window: AROUND, stop: null });
  draw();
  $("list").scrollTop = 0;
  readShown();
});
/** The exact detours and the free points of the chargers just added to the list. */
function readShown() {
  if (!state.stopAt) return;
  measure(view().reachable.slice(0, 40).map((row) => row.id));
  readStatus();
}
for (const [id, side] of [["earlier", "from"], ["further", "to"]]) {
  $(id).addEventListener("click", () => {
    const { from, to, [id]: next } = view().around;
    state.window = { from, to, [side]: next };
    draw();
    readShown();
  });
}
$("around-open").addEventListener("click", () => {
  for (const box of $("around-choices").querySelectorAll("input")) box.checked = state.settings.around.includes(box.value);
  $("around-dialog").showModal();
});
$("around-choices").replaceChildren(...AROUND_CHOICES.map(([symbol, label]) => {
  const choice = make("label", null, "check");
  choice.append(Object.assign(make("input"), { type: "checkbox", value: symbol }), icon(symbol), label);
  return choice;
}));
$("around-choices").addEventListener("change", () => {
  set("around", [...$("around-choices").querySelectorAll(":checked")].map((box) => box.value));
  draw();
});
$("max-detour").addEventListener("change", (event) => { set("maxDetourMin", Number(event.target.value)); draw(); });
$("min-power").addEventListener("change", (event) => {
  set("minPowerKw", Number(event.target.value));
  if (state.trip) show("Nouvelles bornes…", { keepRoute: true });
});
$("stop-close").addEventListener("click", () => pick(state.stop));
function step(by) {
  const along = choices(view()), next = along[along.findIndex((row) => row.id === state.stop) + by];
  if (!next) return;
  pick(next.id, true);
  closer = Boolean(map);
  map?.approach(next, framing());
}
$("stop-previous").addEventListener("click", () => step(-1));
$("stop-next").addEventListener("click", () => step(1));
let touch = null;
$("stop-sheet").addEventListener("touchstart", ({ touches }) => { touch = touches.length === 1 ? touches[0] : null; }, { passive: true });
$("stop-sheet").addEventListener("touchend", ({ changedTouches: [end] }) => {
  if (!touch) return;
  const across = end.clientX - touch.clientX, down = end.clientY - touch.clientY;
  touch = null;
  if (Math.abs(across) > 50 && Math.abs(across) > 2 * Math.abs(down)) step(across < 0 ? 1 : -1);
});
$("leave").addEventListener("click", (event) => {
  const { plan, rows } = view();
  leadTo(event, state.trip.destination, false, leave, (plan?.stops ?? []).map((stop) => rows.find((row) => row.id === stop.id)));
});
$("resume").addEventListener("click", (event) => leadTo(event, state.trip.destination, true, () => { state.target = null; saveTrip(); draw(); }));
$("finish").addEventListener("click", finish);
/** Opens or closes the search of a charger by name. */
function look(open) {
  state.finding = open;
  state.find = $("find").value = "";
  $("find").hidden = !open;
  $("find-open").setAttribute("aria-expanded", String(open));
  draw();
  if (open) $("find").focus();
}
for (const id of ["find-open", "find-trip"]) $(id).addEventListener("click", () => look(!state.finding));
$("find").addEventListener("input", (event) => { state.find = event.target.value; state.stop = null; draw(); });
for (const id of ["later", "hidden-stops"]) {
  $(id).addEventListener("toggle", () => {
    if ($(id).open && state.trip) measure(view()[id === "later" ? "later" : "hidden"].slice(0, 40).map((row) => row.id));
  });
}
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

let stale = false; // a newer version has been installed
/** Starts the new version, but never on the road nor under the fingers: it waits for the next quiet moment. */
function renewed() {
  if (!stale || state.driving || state.busy || state.finding || state.stop || document.querySelector("dialog[open]")) return false;
  stale = false;
  saveTrip();
  location.reload();
  return true;
}

let lock = null;
async function keepAwake() {
  if (!state.driving || document.hidden || (lock && !lock.released)) return;
  try { lock = await navigator.wakeLock?.request("screen"); } catch { /* low battery: the phone decides */ }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  navigator.serviceWorker?.getRegistration().then((found) => found?.update()).catch(() => {}); // the page may stay open for days
  keepAwake();
  readBattery();
  if (Date.now() - (state.statusAt ?? 0) > STATUS_MS) readStatus();
  refreshIfNeeded();
});

// ---------------------------------------------------------------- start

barColor();
if ("serviceWorker" in navigator) {
  let known = Boolean(navigator.serviceWorker.controller); // else this is the first visit: nothing to replace
  navigator.serviceWorker.addEventListener("controllerchange", () => { stale = known; known = true; renewed(); });
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}
const kept = restoreTrip();
if (kept) shownEnds = ends();
const shared = await readShared().catch(() => false);
startMap();
draw();
if (kept && !shared) {
  if (state.driving) { state.nextRefresh = 0; follow(); keepAwake(); readStatus(); lookAround(); } else show("Mise à jour…");
}
readBattery();
setInterval(() => { if (!document.hidden) readBattery(); }, BATTERY_MS);
setInterval(readStatus, STATUS_MS);
setInterval(() => { if (state.driving && !document.hidden) { draw(); refreshIfNeeded(); } }, 15000);
