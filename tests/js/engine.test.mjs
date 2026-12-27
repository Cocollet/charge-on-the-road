import assert from "node:assert/strict";
import { test } from "node:test";

import {
  Odometer, addReading, batteryNow, byPrice, chargeSeconds, consumption, makeLine, markCheapest, markExtraCharges, planCharges, preferCar,
  project, sameRoute, secondsAt, sharedPlace, sortOut, upcoming,
} from "../../chargeontheroad/static/engine.js";

const MIN = 60000;
const stop = (id, km, price, detourSeconds = 0) => ({ id, alongM: km * 1000, price, detourSeconds });
const trip = (...stops) => ({ stops, profile: [[0, 0], [100000, 3600], [200000, 7200]] });

test("projects on the route and scales to its real length", () => {
  const line = makeLine([[46, 5], [47, 5]], 120000);
  const place = project(line, [46.5, 5.001]);
  assert.ok(Math.abs(place.alongM - 60000) < 10);
  assert.ok(place.offsetM > 70 && place.offsetM < 80);
});

test("stays on the current passage when the route comes back on itself", () => {
  const line = makeLine([[46, 5], [47, 5], [46, 5.0001]], 222390);
  assert.ok(project(line, [46.2, 5], 20000).alongM < 30000);
  assert.ok(project(line, [46.2, 5], 200000).alongM > 190000);
});

test("reads the time profile, or an average speed without it", () => {
  assert.equal(secondsAt([[0, 0], [1000, 100], [2000, 300]], 1500), 200);
  assert.equal(secondsAt([[0, 0], [1000, 100]], 5000), 100);
  assert.equal(secondsAt(null, 27000), 1000);
});

test("the example of the design: battery, order and best price", () => {
  const rows = markCheapest(upcoming(trip(stop("a", 22, 0.55), stop("b", 58, 0.49), stop("c", 90, 0.61), stop("d", 131, null)), 0, 48, 29, 15));
  assert.deepEqual(rows.map((r) => Math.round(r.arrival)), [42, 31, 22, 10]);
  assert.deepEqual(rows.map((r) => r.low), [false, false, false, true]);
  assert.deepEqual(rows.filter((r) => r.cheapest).map((r) => r.id), ["b"]);
});

test("never advises a charger out of reach, nor a price it does not know", () => {
  const rows = markCheapest(upcoming(trip(stop("a", 20, 0.6), stop("b", 40, 0.5), stop("far", 190, 0.1), stop("unknown", 30, null)), 0, 50, 29, 15));
  assert.deepEqual(rows.filter((r) => r.cheapest).map((r) => r.id), ["b"]);
});

test("a charger behind disappears, the detour counts in time and battery", () => {
  const rows = upcoming(trip(stop("behind", 10, 0.5), stop("next", 50, 0.5, 240)), 20000, 60, 30, 15);
  assert.deepEqual(rows.map((r) => r.id), ["next"]);
  assert.equal(rows[0].seconds, 30 * 36 + 120);
  assert.ok(rows[0].arrival < 51 && rows[0].arrival > 50);
});

test("without a battery level the list still works", () => {
  const [row] = upcoming(trip(stop("a", 10, 0.5)), 0, null, 29, 15);
  assert.equal(row.arrival, null);
  assert.equal(row.low, false);
});

test("a reading received late is placed where the car was when it was measured", () => {
  const odometer = new Odometer();
  for (let minute = 0; minute <= 20; minute++) odometer.add(minute ? 2000 : 0, minute * MIN);
  assert.equal(odometer.at(10 * MIN), 20000);
  const readings = addReading([], { percent: 50, time: 10 * MIN, driven: odometer.at(10 * MIN), source: "car" });
  const now = batteryNow(readings, odometer.meters, 30, 20 * MIN);
  assert.equal(now.percent, 44);
  assert.equal(now.estimated, false);
  assert.equal(batteryNow(readings, odometer.meters, 30, 40 * MIN).estimated, true);
});

test("an older reading never replaces a newer one", () => {
  const readings = [{ percent: 40, time: 100, driven: 0, source: "typed" }];
  assert.equal(addReading(readings, { percent: 80, time: 50, driven: 0, source: "car" }), readings);
});

test("going back to the car's level drops what was typed since", () => {
  const car = { percent: 75, time: 100, driven: 0, source: "car" };
  const typed = { percent: 60, time: 200, driven: 0, source: "typed" };
  assert.deepEqual(preferCar([typed], car), [car]);
  assert.deepEqual(preferCar([car, typed], car), [car]);
});

test("learns the consumption of the last hour, but not from a short stretch nor across a charge", () => {
  const at = (minute, percent, km) => ({ time: minute * MIN, percent, driven: km * 1000, source: "car" });
  assert.equal(consumption([at(0, 80, 0), at(30, 65, 50)], 23, 30 * MIN), 30);
  assert.equal(consumption([at(0, 80, 0), at(5, 75, 8)], 23, 5 * MIN), 23);
  assert.equal(consumption([at(0, 30, 0), at(20, 80, 1), at(50, 65, 51)], 23, 50 * MIN), 30);
  assert.equal(consumption([at(0, 80, 0), at(30, 50, 50)], 23, 200 * MIN), 23);
  assert.equal(consumption([], 23, 0), 23);
});

const levels = { atStop: 15, atEnd: 15, most: 100 };
const long = (...stops) => ({ stops: stops.map((s) => ({ powerKw: 300, ...s })), profile: [[0, 0], [690000, 25200]] });

test("a cheap charger met too early is not advised when it costs one more stop", () => {
  // 100 % covers 293 km down to 15 %; leaving at 80 % covers 224 km
  const route = long(stop("early", 100, 0.39), stop("late", 270, 0.55));
  const mark = (most) => markCheapest(markExtraCharges(upcoming(route, 0, 100, 29, 15), 480000, 100, 29, { ...levels, most }));
  assert.deepEqual(mark(80).map((r) => r.extraCharges), [1, 0]);
  assert.deepEqual(mark(80).filter((r) => r.cheapest), []);
  assert.equal(mark(100)[0].extraCharges, 1);
  // Shorter trip: one stop is enough wherever it is
  const near = markCheapest(markExtraCharges(upcoming(route, 0, 100, 29, 15), 320000, 100, 29, levels));
  assert.deepEqual(near.map((r) => [r.id, r.extraCharges, r.cheapest]), [["early", 0, true], ["late", 0, false]]);
});

test("plans as few stops as possible, then the cheapest ones", () => {
  const route = long(stop("a", 100, 0.39), stop("b", 236, 0.55), stop("c", 250, 0.75), stop("d", 480, 0.52), stop("e", 560, null));
  const plan = planCharges(upcoming(route, 0, 100, 29, 15), 690000, 100, 29, levels);
  assert.deepEqual(plan.stops.map((s) => s.id), ["b", "d"]);
  assert.ok(plan.stops.every((s) => s.from >= 15 && s.to <= 100));
  assert.ok(plan.cost > 40 && plan.cost < 80, String(plan.cost));
});

test("no plan is invented without enough chargers, and none is needed for a short trip", () => {
  assert.equal(planCharges(upcoming(long(stop("a", 100, 0.5)), 0, 100, 29, 15), 690000, 100, 29, levels), null);
  assert.equal(planCharges([], 690000, null, 29, levels), null);
  assert.deepEqual(planCharges([], 100000, 80, 29, levels).stops, []);
});

test("the level kept at the destination has its own limit", () => {
  const rows = upcoming(long(stop("a", 100, 0.5)), 0, 80, 29, 15);
  assert.equal(planCharges(rows, 150000, 80, 29, levels).stops.length, 0);
  assert.equal(planCharges(rows, 150000, 80, 29, { ...levels, atEnd: 50 }).stops.length, 1);
});

test("an unknown price is counted apart, never as free", () => {
  const plan = planCharges(upcoming(long(stop("a", 200, null)), 0, 90, 29, 15), 400000, 90, 29, levels);
  assert.deepEqual([plan.cost, plan.unknownPrices], [0, 1]);
});

test("a full charge takes much longer than one to 80 %", () => {
  assert.ok(Math.abs(chargeSeconds(10, 80, 350) / 60 - 25) < 3);
  assert.ok(chargeSeconds(80, 100, 350) > chargeSeconds(10, 50, 350));
  assert.ok(chargeSeconds(10, 80, 50) > 3600);
});

test("sorts out what is out of reach and what is too far from the route", () => {
  const rows = upcoming(trip(stop("a", 10, 0.5), stop("far-off", 20, 0.4, 600), stop("b", 190, 0.5)), 0, 50, 29, 15);
  const found = sortOut(rows, 5);
  assert.deepEqual([found.reachable, found.later, found.hidden].map((l) => l.map((r) => r.id)), [["a"], ["b"], ["far-off"]]);
});

test("by price: unknown ones last, too tight ones after", () => {
  const rows = upcoming(trip(stop("tight", 60, 0.3), stop("none", 5, null), stop("b", 10, 0.6), stop("a", 20, 0.5)), 0, 30, 29, 15);
  assert.deepEqual(byPrice(rows).map((r) => r.id), ["a", "b", "none", "tight"]);
});

test("finds the route already followed among the new ones", () => {
  const east = makeLine([[46, 5], [47, 6], [48, 5]], 300000), west = makeLine([[46, 5], [47, 4], [48, 5]], 300000);
  assert.equal(sameRoute([east, west], makeLine([[46.5, 4.5], [47, 4], [48, 5]], 250000)), 1);
});

test("keeps the name and address of a place shared by Google Maps", () => {
  assert.equal(sharedPlace("Gare\nPlace de la Gare 1, Exempleville\nhttps://maps.app.goo.gl/abc"), "Gare, Place de la Gare 1, Exempleville");
  assert.equal(sharedPlace("https://maps.app.goo.gl/abc"), "");
  assert.equal(sharedPlace(null), "");
});
