// Everything computed on the phone: position on the route, time, battery and what to highlight.
// No page, no network here: these functions keep working without a connection, and are tested alone.

const EARTH_RADIUS_M = 6371000;
const RAD = Math.PI / 180;
const FALLBACK_SPEED = 27; // m/s, about 97 km/h: used when the time profile is not available
const DETOUR_SPEED = 13; // m/s, about 47 km/h between the motorway and the charger
const PASSED_M = 150;
const FRESH_MS = 15 * 60 * 1000;
const STOP_S = 240; // parking, plugging in, paying
const EURO_PER_MINUTE = 0.5; // ten minutes lost are not worth five euros saved
const ASSUMED_PRICE = 0.75; // to compare a charger without a known price, never shown nor added up
const LOW_ENOUGH = 40; // percent: nobody stops to charge a battery that is still three quarters full
const LEFT_VALUE = 0.35; // euros per kWh still in the battery at the destination, to compare plans
const LOSSES = 1.08;
// Battery that can be used, and charging power by level: a large electric SUV, from the curves published for
// it and, above 80 %, from a real charge, which held its power better than they say
export const CAR = { usableKwh: 79, curve: [[0, 130], [10, 175], [30, 175], [50, 140], [60, 115], [70, 95], [80, 78], [85, 71], [90, 63], [95, 49], [100, 27]] };

/** The same car with a cold battery: it takes about 100 kW at most near freezing (one real charge), and its
    full power from 20 °C. In between, a straight line. */
export function inWeather(celsius, car = CAR) {
  if (celsius === null || celsius === undefined || celsius >= 20) return car;
  const most = 100 + (Math.max(celsius, 5) - 5) / 15 * 75;
  return { ...car, curve: car.curve.map(([level, kw]) => [level, Math.min(kw, most)]) };
}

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

/** Price of a charger at a given time (ms). `price` is in euros, to compare and add up; `local` is what
    the driver sees at the charger. */
export function priceAt(stop, time) {
  let line = null;
  for (const entry of stop.prices ?? []) if (!line || entry.from * 1000 <= time) line = entry;
  if (!line || line.price === null) return { price: null, local: null, currency: "EUR", fees: [], euros: 1 };
  const euros = stop.euros ?? 1;
  return { price: line.price * euros, local: line.price, currency: line.currency ?? "EUR", fees: line.fees ?? [], euros };
}

/** What comes on top of the energy for a charge this long, in euros. Fees due only when staying plugged
    in afterwards, or when the site is crowded, are told but not counted. */
export function feesCost(row, minutes) {
  let total = 0;
  for (const fee of row.fees ?? []) {
    if (fee.kind === "flat") total += fee.amount;
    if (fee.kind === "time") total += Math.max(0, Math.min(minutes, fee.to ?? Infinity) - fee.from) * (fee.amount / 60);
  }
  return total * (row.euros ?? 1);
}

/** Below the level to keep, but the car gets there: shown as such, and possible for who asks for it. */
export const LEAST = 5;

/** The chargers ahead, in the order they are met. `start`: when the car leaves where it is, in ms. */
export function upcoming(route, alongM, percent, per100km, atStop, start = 0) {
  const now = secondsAt(route.profile, alongM);
  return route.stops
    .filter((stop) => stop.alongM > alongM - PASSED_M)
    .map((stop) => {
      const meters = Math.max(0, stop.alongM - alongM);
      const detour = stop.detourSeconds / 2;
      const seconds = Math.max(0, secondsAt(route.profile, stop.alongM) - now) + detour;
      const arrival = percent === null ? null : percent - used(meters, detour, per100km);
      return {
        ...stop, ...priceAt(stop, start + seconds * 1000), meters, seconds, arrival, wait: 0,
        low: arrival !== null && Math.round(arrival) < atStop,
        tight: arrival !== null && Math.round(arrival) < atStop && arrival >= LEAST, cheapest: false, extraCharges: 0,
      };
    });
}

/** With the stops of a plan made before: later arrivals, the price at that time and the battery left. A
    charger that the car can reach right away keeps its own time: it is another choice for the first stop. */
export function afterPlan(rows, plan, per100km, start) {
  if (!plan?.stops.length) return rows;
  return rows.map((row) => {
    const before = plan.stops.filter((stop) => stop.meters < row.meters && stop.id !== row.id);
    if (!before.length || ((!row.low || row.tight) && !plan.stops.some((stop) => stop.id === row.id))) return row;
    const last = before[before.length - 1];
    const wait = before.reduce((sum, stop) => sum + stop.spent, 0);
    const recharged = last.to - used(row.meters - last.meters, (last.detourSeconds + row.detourSeconds) / 2, per100km);
    return { ...row, ...priceAt(row, start + (row.seconds + wait) * 1000), wait, recharged };
  });
}

const used = (meters, detourSeconds, per100km) => ((meters + detourSeconds * DETOUR_SPEED) / 1000) * (per100km / 100);

/** Charges still needed if the car stops first at each of these chargers and leaves at `most` %, compared
    with the fewest possible: a cheap charger met too early may cost one more stop. */
export function markExtraCharges(rows, totalM, percent, per100km, { atStop, atEnd, most }) {
  if (percent === null || percent - used(totalM, 0, per100km) >= atEnd) return rows;
  const after = chargesAfter(rows, totalM, per100km, { atStop, atEnd, most });
  const fewest = Math.min(...rows.map((row, i) => (row.low ? Infinity : after[i])));
  if (!Number.isFinite(fewest)) return rows;
  return rows.map((row, i) => ({ ...row, extraCharges: row.low ? 0 : after[i] - fewest })); // Infinity: a dead end
}

/** For each charger: how many more charges after leaving it at `most` %. */
function chargesAfter(rows, totalM, per100km, { atStop, atEnd, most }) {
  const after = new Array(rows.length).fill(Infinity);
  for (let i = rows.length - 1; i >= 0; i--) {
    const out = rows[i].detourSeconds / 2;
    if (most - used(totalM - rows[i].meters, out, per100km) >= atEnd) { after[i] = 0; continue; }
    for (let j = i + 1; j < rows.length; j++) {
      const level = most - used(rows[j].meters - rows[i].meters, out + rows[j].detourSeconds / 2, per100km);
      if (level >= atStop) after[i] = Math.min(after[i], 1 + after[j]);
    }
  }
  return after;
}

/** The chargers that could take the place of one stop of the plan (`number`, from 1), the others staying as
    they are: reached from the stop before, and leading to the one after. */
export function insteadOf(number, rows, plan, totalM, percent, per100km, { atStop, atEnd, most }) {
  const { stops } = plan, from = stops[number - 2] ?? { meters: 0, detourSeconds: 0, to: percent };
  const to = stops[number] ?? { meters: totalM, detourSeconds: 0 };
  const left = (level, a, b) => level - used(b.meters - a.meters, (a.detourSeconds + b.detourSeconds) / 2, per100km);
  return rows.filter((row) => row.id === stops[number - 1].id || (!stops.some((stop) => stop.id === row.id)
    && row.meters > from.meters && row.meters < to.meters
    && left(from.to, from, row) >= Math.min(atStop, LEAST) && left(most, row, to) >= (stops[number] ? atStop : atEnd)));
}

/** The cheapest charger within reach, among those that do not add a stop to the trip. */
export function markCheapest(rows) {
  const eligible = rows.filter((row) => !row.low && !row.down && row.price !== null && !row.extraCharges);
  if (eligible.length < 2) return rows;
  const best = eligible.reduce((a, b) => (b.price < a.price ? b : a));
  return rows.map((row) => (row === best ? { ...row, cheapest: true } : row));
}

/** Within reach with the battery to keep, after a charge, and left out because of the detour. */
export function sortOut(rows, maxDetourMin) {
  const kept = rows.filter((row) => row.detourSeconds <= maxDetourMin * 60 + 30);
  const hidden = rows.filter((row) => !kept.includes(row));
  const reachable = kept.filter((row) => !row.low || row.tight);
  const later = kept.filter((row) => row.low && !row.tight);
  return { kept, reachable, later, hidden };
}

/** What to show around a time wanted. `offs`: how far from it each charger is met, in ms and in order.
    Nothing there: up to the closest one on each side. `earlier` and `further`: the next bound on that side,
    one more step or as far as the next charger; null when there is none left. */
export function aroundTime(offs, { from, to }) {
  const step = 30 * 60000, margin = 5 * 60000; // traffic and exact detours move the times a little
  const before = (bound) => offs.findLast((off) => off < bound), after = (bound) => offs.find((off) => off > bound);
  const empty = !offs.some((off) => off >= from && off <= to);
  if (empty) [from, to] = [(before(from) ?? from + margin) - margin, (after(to) ?? to - margin) + margin];
  const earlier = before(from), further = after(to);
  return {
    from, to, empty, earlier: earlier === undefined ? null : Math.min(earlier - margin, from - step),
    further: further === undefined ? null : Math.max(further + margin, to + step),
  };
}

export function byPrice(rows) {
  const group = (row) => (row.down ? 2 : 0) + (row.extraCharges ? 1 : 0);
  return [...rows].sort((a, b) => group(a) - group(b) || (a.price ?? 99) - (b.price ?? 99) || a.meters - b.meters);
}

/** Seconds of charging from one level to another. */
export function chargeSeconds(from, to, powerKw, car = CAR) {
  let seconds = 0;
  for (let level = Math.max(0, Math.floor(from)); level < to; level++) {
    const i = car.curve.findIndex((point) => point[0] > level);
    const [l0, p0] = car.curve[i - 1], [l1, p1] = car.curve[i];
    const kw = Math.min(powerKw * 0.95, p0 + ((level - l0) / (l1 - l0)) * (p1 - p0));
    seconds += (Math.min(1, to - level) / 100) * car.usableKwh / kw * 3600;
  }
  return seconds;
}

/** In euros, against stopping on a battery still well charged: a little above 40 %, then no price makes up for it. */
const tooEarly = (level) => Math.max(0, level - LOW_ENOUGH) + Math.max(0, level - LOW_ENOUGH - 10) * 5;

/** The stops to make: as few as possible, met with a battery low enough, then the best mix of time and
    price, each charge going to `most` %. `required`: ids of stops the person wants. When the level wanted at the destination cannot
    be reached, the plan that comes closest, with `short`. Null when the known chargers are not enough.
    Levels are handled percent by percent. */
export function planCharges(rows, totalM, percent, per100km, { atStop, atEnd, most, required = [] }, car = CAR) {
  if (percent === null) return null;
  const n = rows.length, end = n + 1, size = 101;
  const cost = new Float64Array((n + 2) * size).fill(Infinity);
  const from = new Int32Array((n + 2) * size).fill(-1), left = new Int16Array((n + 2) * size);
  const meters = [0, ...rows.map((row) => row.meters), totalM];
  const detour = [0, ...rows.map((row) => row.detourSeconds), 0];
  const wanted = [false, ...rows.map((row) => required.includes(row.id)), false];
  const lowest = Math.min(atStop, 1);
  const start = Math.min(100, Math.max(0, Math.floor(percent)));
  cost[start] = 0;
  for (let i = 0; i <= n; i++) {
    const row = rows[i - 1];
    for (let level = 0; level < size; level++) {
      const here = cost[i * size + level];
      if (here === Infinity) continue;
      let target = level, spent = here;
      if (row) {
        if (level + 5 > most && !wanted[i]) continue;
        target = Math.max(level, most);
        const seconds = chargeSeconds(level, target, row.powerKw, car);
        const money = energy(level, target, car) * (row.price ?? ASSUMED_PRICE) + feesCost(row, seconds / 60);
        const early = wanted[i] ? 0 : tooEarly(level);
        spent += early + 1000 + ((seconds + STOP_S + detour[i]) / 60) * EURO_PER_MINUTE + money; // 1000: one stop less wins over everything
      }
      for (let j = i + 1; j <= end; j++) {
        const gap = meters[j] - meters[i];
        if (target - used(gap, 0, per100km) < lowest) break;
        const arrival = Math.floor(target - used(gap, (detour[i] + detour[j]) / 2, per100km));
        if (arrival >= (j === end ? 1 : wanted[j] ? Math.min(atStop, LEAST) : atStop)) {
          const at = j * size + arrival;
          if (spent < cost[at]) { cost[at] = spent; from[at] = i * size + level; left[at] = target; }
        }
        if (wanted[j]) break; // not one to drive past
      }
    }
  }
  let best = -1, least = Infinity;
  for (let level = 0; level < size; level++) {
    const at = end * size + level;
    if (cost[at] === Infinity) continue;
    // Never enough at the end: the most. Enough: the cheapest, what is left in the battery being worth something
    const value = cost[at] - energy(0, level, car) * LEFT_VALUE;
    if (best < 0 || best % size < atEnd || value < least) { best = at; least = value; }
  }
  if (best < 0) return null;
  const plan = { stops: [], seconds: 0, cost: 0, unknownPrices: 0, arrival: best % size, short: best % size < atEnd };
  const stops = [];
  for (let at = best; from[at] >= 0; at = from[at]) {
    const i = Math.floor(from[at] / size), level = from[at] % size;
    if (i > 0) stops.unshift({ row: rows[i - 1], from: level, to: left[at] });
  }
  for (const { row, from: low, to } of stops) {
    const seconds = Math.round(chargeSeconds(low, to, row.powerKw, car));
    const money = row.price === null ? null : energy(low, to, car) * row.price + feesCost(row, seconds / 60);
    const spent = seconds + STOP_S + row.detourSeconds;
    plan.stops.push({ id: row.id, meters: row.meters, detourSeconds: row.detourSeconds, from: low, to, seconds, spent, cost: money });
    plan.seconds += spent;
    if (money === null) plan.unknownPrices++; else plan.cost += money;
  }
  return plan;
}

/** Why there is no plan: not enough battery for the first charger, or no charger over a long stretch. */
export function whyNoPlan(rows, totalM, percent, per100km, { atStop, most }) {
  if (percent === null) return null;
  const need = (row) => Math.ceil(atStop + used(row.meters, row.detourSeconds / 2, per100km));
  if (!rows.some((row) => percent >= need(row))) {
    if (!rows.length) return { kind: "none" };
    const first = rows.reduce((a, b) => (need(b) < need(a) ? b : a));
    return { kind: "start", need: need(first), meters: first.meters };
  }
  // As far as the car gets from one charger to the next
  let reached = Math.max(...rows.filter((row) => percent >= need(row)).map((row) => row.meters));
  for (const row of rows) {
    if (row.meters <= reached) continue;
    const near = rows.some((r) => r.meters <= reached
      && most - used(row.meters - r.meters, (row.detourSeconds + r.detourSeconds) / 2, per100km) >= atStop);
    if (near) reached = row.meters;
  }
  const next = rows.find((row) => row.meters > reached);
  return { kind: "gap", from: reached, to: next?.meters ?? totalM };
}

const energy = (from, to, car) => ((to - from) / 100) * car.usableKwh * LOSSES;

/** Which of these routes is the one followed until now: part of its points found on each of them. */
export function sameRoute(lines, previous) {
  const points = previous.points.filter((_, i) => i % Math.ceil(previous.points.length / 60) === 0);
  const shares = lines.map((line) => points.filter((point) => project(line, point).offsetM < 400).length);
  return Math.max(0, shares.indexOf(Math.max(...shares)));
}

/** Text shared by Google Maps: « Name\nAddress\nhttps://maps.app.goo.gl/… ». */
export function sharedPlace(text) {
  const lines = (text || "").split(/\r?\n/).map((line) => line.replace(/https?:\/\/\S+/g, "").trim()).filter(Boolean);
  return lines.slice(0, 2).join(", ").slice(0, 200);
}
