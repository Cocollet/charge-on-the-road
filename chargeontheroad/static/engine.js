// Everything computed on the phone: position on the route, time, battery and what to highlight.
// No page, no network here: these functions keep working without a connection, and are tested alone.

const EARTH_RADIUS_M = 6371000;
const RAD = Math.PI / 180;
const FALLBACK_SPEED = 27; // m/s, about 97 km/h: used when the time profile is not available
const DETOUR_SPEED = 13; // m/s, about 47 km/h between the motorway and the charger
const PASSED_M = 150;
const FRESH_MS = 15 * 60 * 1000;

export function distance(a, b) {
  const lat1 = a[0] * RAD, lat2 = b[0] * RAD;
  const h = Math.sin((lat2 - lat1) / 2) ** 2
    + Math.cos(lat1) * Math.cos(lat2) * Math.sin(((b[1] - a[1]) * RAD) / 2) ** 2;
  return 2 * EARTH_RADIUS_M * Math.asin(Math.sqrt(h));
}

/** The simplified line is a little shorter than the real route: distances on it are scaled back. */
export function makeLine(points, lengthM) {
  const at = [0];
  for (let i = 1; i < points.length; i++) at.push(at[i - 1] + distance(points[i - 1], points[i]));
  const drawn = at[at.length - 1];
  return { points, at, scale: drawn ? lengthM / drawn : 1 };
}

/** Nearest place on the route. `near` (metres from the start) keeps to the current passage where a
    route runs twice along the same road. */
export function project(line, position, near = null) {
  const metre = RAD * EARTH_RADIUS_M;
  const scale = Math.cos(position[0] * RAD);
  let best = null;
  for (let i = 0; i < line.points.length - 1; i++) {
    const a = line.points[i], b = line.points[i + 1];
    const ax = (a[1] - position[1]) * scale * metre, ay = (a[0] - position[0]) * metre;
    const dx = (b[1] - a[1]) * scale * metre, dy = (b[0] - a[0]) * metre;
    const squared = dx * dx + dy * dy;
    const ratio = squared ? Math.min(Math.max(-(ax * dx + ay * dy) / squared, 0), 1) : 0;
    const offsetM = Math.hypot(ax + ratio * dx, ay + ratio * dy);
    const alongM = (line.at[i] + ratio * (line.at[i + 1] - line.at[i])) * line.scale;
    const cost = offsetM + (near === null ? 0 : Math.min(Math.abs(alongM - near) / 50, 400));
    if (!best || cost < best.cost) best = { alongM, offsetM, cost };
  }
  return { alongM: best.alongM, offsetM: best.offsetM };
}

export function secondsAt(profile, alongM) {
  if (!profile || profile.length < 2) return alongM / FALLBACK_SPEED;
  for (let i = 1; i < profile.length; i++) {
    if (alongM <= profile[i][0]) {
      const [m0, s0] = profile[i - 1], [m1, s1] = profile[i];
      return m1 > m0 ? s0 + ((alongM - m0) / (m1 - m0)) * (s1 - s0) : s1;
    }
  }
  return profile[profile.length - 1][1];
}

/** Distance driven since the start, whatever the route: battery readings are placed on it by their time. */
export class Odometer {
  constructor(saved = null) {
    this.meters = saved?.meters ?? 0;
    this.log = saved?.log ?? [];
  }

  add(meters, time) {
    this.meters += Math.max(0, meters);
    const last = this.log[this.log.length - 1];
    if (!last || time - last[0] >= 30000) this.log.push([time, this.meters]);
    if (this.log.length > 400) this.log.splice(0, this.log.length - 400);
  }

  at(time) {
    if (!this.log.length || time >= this.log[this.log.length - 1][0]) return this.meters;
    if (time <= this.log[0][0]) return this.log[0][1];
    const i = this.log.findIndex((entry) => entry[0] >= time);
    const [t0, m0] = this.log[i - 1], [t1, m1] = this.log[i];
    return m0 + ((time - t0) / (t1 - t0)) * (m1 - m0);
  }
}

/** Battery readings: {percent, time, driven, source}. The latest one is the reference. */
export function addReading(readings, reading) {
  const last = readings[readings.length - 1];
  if (last && reading.time <= last.time) return readings;
  return [...readings, reading].slice(-40);
}

/** Back to the level given by the car: what was typed since then is dropped. */
export function preferCar(readings, reading) {
  return addReading(readings.filter((r) => r.source === "car" || r.time <= reading.time), reading);
}

/** Percent for 100 km: what the car used during the last hour, else the value for the weather. */
export function consumption(readings, fallback, now) {
  const recent = readings.filter((r) => now - r.time <= 3600 * 1000);
  let start = 0;
  for (let i = 1; i < recent.length; i++) if (recent[i].percent > recent[i - 1].percent) start = i; // charged
  const used = recent.slice(start);
  if (used.length < 2) return fallback;
  const first = used[0], last = used[used.length - 1];
  const km = (last.driven - first.driven) / 1000, percent = first.percent - last.percent;
  // Cars often report steps of 5 %: a short stretch would say nothing
  if (km < 30 || percent < 10) return fallback;
  return Math.min(Math.max((percent / km) * 100, 14), 45);
}

export function batteryNow(readings, driven, per100km, now) {
  const last = readings[readings.length - 1];
  if (!last) return null;
  const km = Math.max(0, driven - last.driven) / 1000;
  const percent = Math.max(0, last.percent - (km * per100km) / 100);
  const fresh = last.source === "car" && now - last.time <= FRESH_MS;
  return { percent, ageMs: now - last.time, source: last.source, estimated: !fresh && km > 1 };
}

/** The list shown on the road, in the order the chargers are met. */
export function upcoming(trip, alongM, percent, per100km, alertPercent) {
  const now = secondsAt(trip.profile, alongM);
  const rows = trip.stops
    .filter((stop) => stop.alongM > alongM - PASSED_M)
    .map((stop) => {
      const meters = Math.max(0, stop.alongM - alongM);
      const detour = stop.detourSeconds / 2;
      const seconds = Math.max(0, secondsAt(trip.profile, stop.alongM) - now) + detour;
      const km = meters / 1000 + (detour * DETOUR_SPEED) / 1000;
      const arrival = percent === null ? null : percent - (km * per100km) / 100;
      return {
        ...stop, meters, seconds, arrival,
        low: arrival !== null && arrival < alertPercent,
        cheapest: false,
      };
    });
  const eligible = rows.filter((row) => !row.low && row.price !== null);
  if (eligible.length > 1) {
    const lowest = Math.min(...eligible.map((row) => row.price));
    eligible.find((row) => row.price === lowest).cheapest = true;
  }
  return rows;
}

/** How many charges the trip needs, each one up to 80 %. */
export function chargesNeeded(lengthM, percent, per100km, alertPercent) {
  if (percent === null) return null;
  const missing = (lengthM / 1000) * (per100km / 100) - Math.max(0, percent - alertPercent);
  return missing <= 0 ? 0 : Math.ceil(missing / (80 - alertPercent));
}

/** Text shared by Google Maps: « Name\nAddress\nhttps://maps.app.goo.gl/… ». */
export function sharedPlace(text) {
  const lines = (text || "").split(/\r?\n/).map((line) => line.replace(/https?:\/\/\S+/g, "").trim()).filter(Boolean);
  return lines.slice(0, 2).join(", ").slice(0, 200);
}
