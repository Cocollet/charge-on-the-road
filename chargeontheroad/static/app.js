import {
  Odometer, addReading, batteryNow, chargesNeeded, consumption, distance, makeLine, preferCar, project, sharedPlace, upcoming,
} from "./engine.js";

const REFRESH_MS = 5 * 60 * 1000;
const RETRY_MS = 45 * 1000;
const BATTERY_MS = 2 * 60 * 1000; // the server asks the car every ten minutes at most
const OFF_ROUTE_M = 300;
const KEEP_MS = 30 * 24 * 3600 * 1000;
const DEFAULTS = { minPowerKw: 150, maxDetourMin: 5, alertPercent: 15 };

const $ = (id) => document.getElementById(id);
const meta = (name) => document.querySelector(`meta[name="${name}"]`);

const state = {
  screen: "destination",
  settings: { ...DEFAULTS, ...load("settings") },
  destination: null,
  origin: null, // place typed as departure; null = current position
  trip: null,
  line: null,
  approximate: false, // times worked out here, without traffic
  position: null, // {lat, lng, heading, time, accuracy}
  alongM: 0,
  odometer: new Odometer(load("odometer")),
  readings: load("readings") || [],
  car: { connected: false },
  offRoute: 0,
  nextRefresh: 0,
  refreshing: false,
  problem: null, // null | "offline" | "session" | text from the server
};

// ---------------------------------------------------------------- storage on this phone

function load(name) {
  try { return JSON.parse(localStorage.getItem(name)); } catch { return null; }
}

function save(name, value) {
  try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* full or refused: the page still works */ }
}

/** What Google computed (times, detours) is not kept: only coordinates, for 30 days, and open data. */
function saveTrip() {
  const { trip, destination } = state;
  save("trip", {
    savedAt: Date.now(), destination, line: trip.line, lengthM: trip.lengthM, consumption: trip.consumption,
    stops: trip.stops.map(({ seconds, detourSeconds, ...open }) => open), end: trip.destination,
  });
}

function restoreTrip() {
  const kept = load("trip");
  if (!kept || Date.now() - kept.savedAt > KEEP_MS) { localStorage.removeItem("trip"); return false; }
  state.destination = kept.destination;
  setTrip({
    calculatedAt: null, line: kept.line, lengthM: kept.lengthM, consumption: kept.consumption, profile: null,
    destination: kept.end, hidden: 0, seconds: null, stops: kept.stops.map((stop) => ({ ...stop, detourSeconds: 0 })),
  });
  state.approximate = true;
  return true;
}

// ---------------------------------------------------------------- server

class ApiError extends Error {
  constructor(kind, message) { super(message || kind); this.kind = kind; }
}

async function api(path, body) {
  const options = { redirect: "manual", signal: AbortSignal.timeout(30000) };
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
  if (error.kind === "session") return "Session expirée : recharge la page pour te reconnecter.";
  return error.message;
}

// ---------------------------------------------------------------- position

function locate() {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) { reject(new Error("Ce navigateur ne donne pas la position.")); return; }
    navigator.geolocation.getCurrentPosition(
      (found) => { onPosition(found); resolve(state.position); },
      (error) => reject(new Error(error.code === 1
        ? "Autorise la position pour cette page, dans les réglages du navigateur."
        : "Position introuvable. Réessaie dehors.")),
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
  if (state.line && !state.origin) {
    const place = project(state.line, here, state.alongM || null);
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
  if (state.screen === "drive") { drawDrive(); refreshIfNeeded(); }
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
      state.car.seen = true;
      state.car.last = { percent: found.percent, time: found.measuredAt ? Math.min(Date.parse(found.measuredAt), Date.now()) : null };
      // Without the time of the measure, a value that has not changed is not a new reading
      const last = state.readings[state.readings.length - 1];
      if (found.measuredAt) record(found.percent, Math.min(Date.parse(found.measuredAt), Date.now()), "car");
      else if (!last || last.percent !== found.percent) record(found.percent, Date.now(), "car");
    }
  } catch { /* the last value stays, with its age */ }
  draw();
}

const dialog = $("battery-dialog");
function editBattery() {
  const level = battery();
  $("battery-input").value = Math.round(level?.percent ?? 80);
  showBatteryInput();
  const { last } = state.car;
  $("battery-from-car").hidden = !last?.time || level?.source !== "typed";
  if (last?.time) $("battery-from-car").textContent = `Valeur de la voiture : ${last.percent}\u00a0%`;
  dialog.showModal();
}
function showBatteryInput() { $("battery-output").value = `${$("battery-input").value} %`; }
$("battery-input").addEventListener("input", showBatteryInput);
dialog.addEventListener("close", () => {
  if (dialog.returnValue === "save") record(Number($("battery-input").value), Date.now(), "typed");
  if (dialog.returnValue === "car") {
    const { percent, time } = state.car.last;
    state.readings = preferCar(state.readings, { percent, time, source: "car", driven: state.odometer.at(time) });
    save("readings", state.readings);
  }
  dialog.returnValue = "";
  draw();
});

// ---------------------------------------------------------------- trip

function setTrip(trip) {
  state.trip = trip;
  state.line = makeLine(trip.line, trip.lengthM);
  state.approximate = false;
  state.offRoute = 0;
  state.alongM = state.position && trip.calculatedAt === null
    ? project(state.line, [state.position.lat, state.position.lng]).alongM : 0;
}

async function calculate() {
  const { position, origin, destination, settings } = state;
  const trip = await api("/api/trip", {
    ...(origin ? { origin: { placeId: origin.id } }
      : { origin: { lat: position.lat, lng: position.lng }, heading: position.heading }),
    destination: destination.id ? { placeId: destination.id } : { lat: destination.lat, lng: destination.lng },
    minPowerKw: settings.minPowerKw, maxDetourMin: settings.maxDetourMin,
  });
  setTrip(trip);
  state.problem = null;
  saveTrip();
}

$("plan").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  button.classList.add("busy");
  button.textContent = "Calcul du trajet…";
  $("setup-error").hidden = true;
  try {
    if (!state.origin) await locate();
    await calculate();
    go("ready");
  } catch (error) {
    $("setup-error").textContent = error.kind ? explain(error) : error.message;
    $("setup-error").hidden = false;
  } finally {
    button.classList.remove("busy");
    button.textContent = "Voir les bornes du trajet";
    allowPlan();
  }
});

async function refreshIfNeeded() {
  if (state.refreshing || !state.position || !state.destination || document.hidden) return;
  const now = Date.now();
  if (now < state.nextRefresh && !(state.offRoute >= 3 && now > state.nextRefresh - REFRESH_MS + 20000)) return;
  state.refreshing = true;
  try {
    await calculate();
    state.nextRefresh = Date.now() + REFRESH_MS;
  } catch (error) {
    state.problem = error.kind === "server" ? error.message : error.kind;
    state.nextRefresh = Date.now() + RETRY_MS;
    state.offRoute = 0;
  } finally {
    state.refreshing = false;
  }
  draw();
}

// ---------------------------------------------------------------- destination

let session = crypto.randomUUID();
let typing = null;
let asked = 0;

let field = "destination"; // the one being filled: both share the list of places found

function allowPlan() {
  $("plan").disabled = !state.destination || Boolean($("origin").value.trim() && !state.origin);
}

for (const name of ["destination", "origin"]) $(name).addEventListener("input", (event) => {
  field = name;
  state[name] = null;
  allowPlan();
  clearTimeout(typing);
  asked++;
  const text = event.target.value.trim();
  if (text.length < 3) { showPlaces([]); return; }
  typing = setTimeout(() => search(text), 350);
});

$("destination-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const first = $("places").querySelector("button");
  if (first) first.click();
});

$("origin-change").addEventListener("click", () => {
  $("origin-here").hidden = true;
  $("origin-field").hidden = false;
  $("origin").focus();
});

function leaveFromHere() {
  state.origin = null;
  $("origin").value = "";
  $("origin-field").hidden = true;
  $("origin-here").hidden = false;
  if (field === "origin") { clearTimeout(typing); asked++; showPlaces([]); }
  allowPlan();
}
$("origin-reset").addEventListener("click", leaveFromHere);

async function search(text) {
  const number = ++asked;
  try {
    const near = state.position ? { lat: state.position.lat, lng: state.position.lng } : null;
    const { places } = await api("/api/places", { text, session, near });
    if (number !== asked) return;
    $("setup-error").hidden = places.length > 0;
    $("setup-error").textContent = "Aucun lieu trouvé.";
    showPlaces(places);
  } catch (error) {
    if (number !== asked) return;
    showPlaces([]);
    $("setup-error").textContent = explain(error);
    $("setup-error").hidden = false;
  }
}

function showPlaces(places) {
  $(field === "origin" ? "origin-field" : "destination-help").after($("places-box"));
  $("places-box").hidden = !places.length;
  $("places").replaceChildren(...places.map((place) => {
    const item = document.createElement("li");
    const button = make("button", place.name);
    button.type = "button";
    if (place.detail) button.append(make("span", place.detail));
    button.addEventListener("click", () => choose(place));
    item.append(button);
    return item;
  }));
}

function choose(place) {
  state[field] = { id: place.id, name: place.name };
  asked++;
  session = crypto.randomUUID();
  $(field).value = place.detail ? `${place.name}, ${place.detail}` : place.name;
  $(field).blur();
  showPlaces([]);
  allowPlan();
}

async function readShared() {
  if (!new URLSearchParams(location.search).has("shared")) return false;
  history.replaceState(history.state, "", "/");
  const cache = await caches.open("shared");
  const text = sharedPlace(await (await cache.match("/shared-text"))?.text());
  await cache.delete("/shared-text");
  if (!text) return false;
  $("destination").value = text;
  search(text);
  return true;
}

// ---------------------------------------------------------------- settings

for (const field of document.querySelectorAll("[data-setting]")) {
  const { setting, unit } = field.dataset;
  const box = field.querySelector(".choices");
  for (const value of box.dataset.values.split(" ").map(Number)) {
    const button = make("button", `${value} ${unit}`);
    button.type = "button";
    button.addEventListener("click", () => {
      state.settings[setting] = value;
      save("settings", state.settings);
      if (setting !== "alertPercent") state.nextRefresh = 0;
      draw();
    });
    button.dataset.value = value;
    box.append(button);
  }
}

$("theme-toggle").addEventListener("click", () => {
  const light = document.documentElement.dataset.theme !== "light";
  if (light) document.documentElement.dataset.theme = "light"; else delete document.documentElement.dataset.theme;
  const shared = meta("cookie-domain").content;
  const domain = shared && location.hostname.endsWith(`.${shared}`) ? `; Domain=${shared}` : "";
  const secure = location.protocol === "https:" ? "; Secure" : "";
  document.cookie = `cc-theme=${light ? "light" : "dark"}; Path=/; Max-Age=31536000; SameSite=Lax${domain}${secure}`;
  drawTheme();
});

function drawTheme() {
  const light = document.documentElement.dataset.theme === "light";
  $("theme-toggle").setAttribute("aria-label", light ? "Passer au thème sombre" : "Passer au thème clair");
  meta("theme-color").content = getComputedStyle(document.documentElement).getPropertyValue("--cc-surface").trim();
}

// ---------------------------------------------------------------- screens

function go(screen, { push = true } = {}) {
  if (push && screen !== state.screen) history.pushState({ screen }, "");
  state.screen = screen;
  if (screen === "drive") { follow(); keepAwake(); }
  draw();
  window.scrollTo(0, 0);
}

for (const element of document.querySelectorAll("[data-go]")) element.addEventListener("click", () => go(element.dataset.go));
for (const element of document.querySelectorAll("[data-edit-battery]")) element.addEventListener("click", editBattery);
$("settings-back").addEventListener("click", () => history.back());
window.addEventListener("popstate", (event) => go(event.state?.screen || "destination", { push: false }));
for (const id of ["open-waze", "open-google"]) $(id).addEventListener("click", () => {
  state.nextRefresh = Date.now() + REFRESH_MS;
  if (state.origin) { // on the road, only the real position counts
    leaveFromHere();
    state.approximate = true;
    state.nextRefresh = 0;
  }
  setTimeout(() => go("drive"), 300);
});

let lock = null;
async function keepAwake() {
  if (state.screen !== "drive" || document.hidden || (lock && !lock.released)) return;
  try { lock = await navigator.wakeLock?.request("screen"); } catch { /* low battery: the phone decides */ }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  keepAwake();
  readBattery();
  if (state.screen === "drive") refreshIfNeeded();
});

// ---------------------------------------------------------------- drawing

function make(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

const euros = (price) => `${price.toFixed(2).replace(".", ",")} €`;
const clock = (time) => new Date(time).toLocaleTimeString("fr-CH", { hour: "2-digit", minute: "2-digit" });

function kilometres(meters) {
  const km = meters / 1000;
  return km < 10 ? `${km.toFixed(1).replace(".", ",")} km` : `${Math.round(km)} km`;
}

function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  if (minutes < 100) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")}`;
}

function age(ms) {
  const minutes = Math.round(ms / 60000);
  if (minutes < 1) return "à l’instant";
  if (minutes < 60) return `il y a ${minutes} min`;
  return minutes < 48 * 60 ? `il y a ${Math.round(minutes / 60)} h` : `il y a ${Math.round(minutes / 1440)} jours`;
}

function batteryNote(level) {
  if (!level) return state.car.connected ? "pas encore reçue" : "à saisir";
  return `${level.source === "car" ? "lu" : "saisi"} ${age(level.ageMs)}`;
}

function draw() {
  for (const screen of document.querySelectorAll(".screen")) screen.hidden = screen.id !== `screen-${state.screen}`;
  ({ destination: drawDestination, ready: drawReady, drive: drawDrive, settings: drawSettings })[state.screen]();
}

function drawDestination() {
  const level = battery();
  $("battery-value").textContent = level ? `${level.estimated ? "~" : ""}${Math.round(level.percent)} %` : "?";
  $("battery-meter").value = level?.percent ?? 0;
  $("battery-edit").textContent = level ? "Corriger" : "Saisir";
  $("battery-note").textContent = level ? capital(batteryNote(level)) : "Indique le niveau affiché par la voiture.";
  const { minPowerKw, maxDetourMin } = state.settings;
  $("settings-summary").replaceChildren(`${minPowerKw} kW au moins`, make("br"), `${maxDetourMin} min de détour au plus`);
}

function drawReady() {
  const { trip, destination } = state;
  if (!trip) { go("destination", { push: false }); return; }
  const level = battery();
  $("ready-destination").textContent = destination.name;
  const traffic = trip.calculatedAt ? ` avec le trafic de ${clock(trip.calculatedAt)}` : "";
  $("ready-summary").textContent = (state.origin ? `Depuis ${state.origin.name}, ` : "") + kilometres(trip.lengthM) + (trip.seconds ? `, ${duration(trip.seconds)}${traffic}` : "");
  $("ready-stops").textContent = trip.stops.length;
  $("ready-priced").textContent = trip.stops.filter((stop) => stop.price !== null).length;
  const charges = chargesNeeded(trip.lengthM, level?.percent ?? null, perHundred(), state.settings.alertPercent);
  $("ready-charges").textContent = charges ?? "?";
  $("ready-charges-label").textContent = charges === 1 ? "recharge à prévoir" : "recharges à prévoir";
  const rows = upcoming(trip, state.alongM, level?.percent ?? null, perHundred(), state.settings.alertPercent);
  $("ready-list").replaceChildren(...rows.slice(0, 3).map((row) => {
    const item = make("li"), text = make("div");
    const arrival = row.arrival === null ? "" : `, arrivée à ${Math.max(0, Math.round(row.arrival))} %`;
    text.append(make("strong", row.name), make("span", kilometres(row.meters) + arrival));
    item.append(text, make("strong", row.price === null ? "?" : euros(row.price), "amount"));
    return item;
  }));
  $("ready-empty").hidden = rows.length > 0;
  $("ready-empty").textContent = nothing(trip);
  const { lat, lng } = trip.destination;
  $("open-waze").href = `https://waze.com/ul?ll=${lat},${lng}&navigate=yes`;
  $("open-google").href = `https://www.google.com/maps/dir/?api=1&destination=${lat},${lng}&travelmode=driving&dir_action=navigate`;
}

function nothing(trip) {
  return trip.hidden
    ? `${trip.hidden} bornes trouvées, toutes avec un détour trop long. Tu peux l’augmenter dans les réglages.`
    : "Aucune borne connue sur ce trajet. Pour l’instant, l’app ne connaît que la France.";
}

function drawDrive() {
  const { trip, destination, settings } = state;
  if (!trip) { go("destination", { push: false }); return; }
  const level = battery();
  const approximate = state.approximate || state.problem !== null;
  $("drive-battery").textContent = level ? `${level.estimated ? "~" : ""}${Math.round(level.percent)} %` : "? %";
  $("drive-battery-note").textContent = batteryNote(level);
  $("drive-destination").textContent = destination.name;
  $("drive-traffic").textContent = trip.calculatedAt ? `trafic de ${clock(trip.calculatedAt)}` : "sans trafic";

  $("drive-banner").hidden = state.problem === null;
  if (state.problem === "offline") banner("Pas de réseau.", " La liste reste, les temps sont estimés.");
  else if (state.problem === "session") banner("Session expirée.", " À l’arrêt, recharge la page pour te reconnecter.");
  else if (state.problem) banner("Pas de nouveau calcul.", ` ${state.problem}`);

  const rows = upcoming(trip, state.alongM, level?.percent ?? null, perHundred(), settings.alertPercent);
  const tilde = approximate ? "~" : "";
  $("stops").classList.toggle("approximate", approximate);
  $("stops").replaceChildren(...rows.slice(0, 20).map((row) => {
    const item = make("li", undefined, row.cheapest ? "cheapest" : "");
    const head = make("div", undefined, "stop-head"), numbers = make("div", undefined, "numbers");
    const detour = Math.round(row.detourSeconds / 60);
    const access = row.onServiceArea ? "sur aire" : detour ? `+${detour} min` : "à la sortie";
    head.append(make("strong", title(row)), make("span", `${row.powerKw} kW, ${access}`));
    const arrival = row.arrival === null ? "?" : `${tilde || (level.estimated ? "~" : "")}${Math.max(0, Math.round(row.arrival))} %`;
    const price = row.price === null ? "?" : euros(row.price);
    const priceNote = row.price === null ? "prix inconnu"
      : row.cheapest ? (row.extraFees ? "moins cher + frais" : "le moins cher") : row.extraFees ? "kWh + frais" : "le kWh";
    numbers.append(
      figure(tilde + duration(row.seconds), kilometres(row.meters)),
      figure(arrival, row.low ? "trop juste" : "à l’arrivée", row.low ? "low" : ""),
      figure(price, priceNote, "price"),
    );
    item.append(head, numbers);
    return item;
  }));
  $("drive-empty").hidden = rows.length > 0;
  $("drive-empty").textContent = trip.stops.length ? "Plus de borne connue avant l’arrivée." : nothing(trip);
  $("drive-hidden").textContent = trip.hidden ? `${trip.hidden} ${trip.hidden > 1 ? "bornes masquées" : "borne masquée"}, détour trop long` : "";
}

function title(row) {
  return row.name.toLowerCase().includes(row.network.toLowerCase()) ? row.name : `${row.network}, ${row.name}`;
}

function figure(value, note, className) {
  const box = make("div", undefined, className);
  box.append(make("strong", value), make("span", note));
  return box;
}

function banner(strong, text) {
  $("drive-banner-text").replaceChildren(make("strong", strong), text);
}

function drawSettings() {
  for (const field of document.querySelectorAll("[data-setting]")) {
    for (const button of field.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(Number(button.dataset.value) === state.settings[field.dataset.setting]));
    }
  }
  const { connected, seen } = state.car;
  $("car-name").textContent = state.car.name || "Ta voiture";
  $("car-badge").textContent = connected ? (seen ? "Connectée" : "En attente") : "Non connectée";
  $("car-badge").classList.toggle("ok", Boolean(connected && seen));
  $("car-text").textContent = connected
    ? "La batterie est demandée à la marque toutes les 10 min, seulement quand l’app est ouverte. Tu peux toujours la corriger."
    : "Saisis la batterie au départ et après chaque recharge. L’app la calcule ensuite avec les kilomètres.";
}

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// ---------------------------------------------------------------- start

if (meta("mascots").content === "yes") {
  for (const image of document.querySelectorAll("[data-mascot]")) {
    image.src = `/theme/mascots/${image.dataset.mascot}.svg`;
    image.hidden = false;
  }
}
drawTheme();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

const kept = restoreTrip();
const recent = kept && Date.now() - load("trip").savedAt < 12 * 3600 * 1000;
const shared = await readShared().catch(() => false);
if (kept && !shared && history.state?.screen === "drive") go("drive", { push: false });
else {
  if (recent) {
    $("resume").textContent = `Reprendre le trajet vers ${state.destination.name}`;
    $("resume").hidden = false;
    const { trip, line, destination } = state;
    $("resume").addEventListener("click", () => {
      if (!state.trip) Object.assign(state, { trip, line, destination, approximate: true, nextRefresh: 0 });
      go("drive");
    });
  }
  Object.assign(state, { trip: null, line: null, destination: null, approximate: false });
  history.replaceState({ screen: "destination" }, ""); go("destination", { push: false });
}
readBattery();
setInterval(() => { if (!document.hidden) readBattery(); }, BATTERY_MS);
setInterval(() => { if (state.screen === "drive" && !document.hidden) { drawDrive(); refreshIfNeeded(); } }, 15000);
