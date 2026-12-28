import assert from "node:assert/strict";
import { test } from "node:test";

import {
  Odometer, addReading, afterPlan, aroundTime, batteryNow, byPrice, chargeSeconds, consumption, feesCost, inWeather, insteadOf, makeLine, markCheapest, markExtraCharges, planCharges, preferCar, priceAt,
  project, sameRoute, secondsAt, sharedPlace, sortOut, upcoming, whyNoPlan,
} from "../../chargeontheroad/static/engine.js";

const MIN = 60000;
const stop = (id, km, price, detourSeconds = 0) => ({ id, alongM: km * 1000, prices: [{ from: 0, price }], detourSeconds });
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

const plan = (rows, km, percent, extra = {}) => planCharges(rows, km * 1000, percent, 29, { ...levels, ...extra });

test("plans as few stops as possible, then the cheapest ones, each charged to the level asked for", () => {
  const route = long(stop("a", 100, 0.39), stop("b", 236, 0.55), stop("c", 250, 0.75), stop("d", 480, 0.52), stop("e", 560, null));
  const found = plan(upcoming(route, 0, 100, 29, 15), 690, 100);
  assert.deepEqual(found.stops.map((s) => [s.id, s.to]), [["b", 100], ["d", 100]]);
  assert.ok(found.stops.every((s) => s.from >= 15));
  assert.ok(found.cost > 60 && found.cost < 90, String(found.cost));
  assert.ok(plan(upcoming(route, 0, 100, 29, 15), 690, 100, { most: 90 }).stops.every((s) => s.to === 90));
});

test("two charges needed: both are made on a low battery, not a small one early on", () => {
  const every = Array.from({ length: 48 }, (_, i) => stop(`${i}`, 10 + i * 12, 0.55 + (i % 5) / 50));
  const found = plan(upcoming(long(...every), 0, 100, 29, 15), 603, 100);
  assert.equal(found.stops.length, 2);
  assert.ok(found.stops.every((s) => s.from >= 15 && s.from <= 50), JSON.stringify(found.stops.map((s) => s.from)));
});

test("not even a very low price is worth a stop on a battery still at 60 %", () => {
  const rows = upcoming(long(stop("cheap", 138, 0.22), stop("low", 215, 0.6), stop("next", 415, 0.5)), 0, 100, 29, 10);
  assert.deepEqual(plan(rows, 603, 100, { atStop: 10 }).stops.map((s) => s.id), ["low", "next"]);
  const alone = upcoming(long(stop("cheap", 138, 0.22), stop("next", 415, 0.5)), 0, 100, 29, 10);
  assert.deepEqual(plan(alone, 603, 100, { atStop: 10 }).stops.map((s) => s.id), ["cheap", "next"]);
});

test("a stop asked for is kept, even when it adds a charge", () => {
  const rows = upcoming(long(stop("a", 100, 0.6), stop("b", 200, 0.5), stop("c", 220, 0.4)), 0, 100, 29, 15);
  const ids = (required) => plan(rows, 400, 100, { required })?.stops.map((s) => s.id);
  assert.deepEqual(ids([]), ["c"]);
  assert.deepEqual(ids(["b"]), ["b"]);
  assert.deepEqual(ids(["a", "c"]), ["a", "c"]);
  assert.equal(plan(rows, 400, 40, { required: ["c"] }), null);
});

test("a level that cannot be reached at the destination gives the best one possible", () => {
  const rows = upcoming(long(stop("a", 100, 0.5), stop("b", 200, 0.5)), 0, 100, 29, 15);
  const found = plan(rows, 300, 100, { atEnd: 90 });
  assert.deepEqual([found.short, found.arrival, found.stops.at(-1).id], [true, 71, "b"]);
  const enough = plan(rows, 300, 100, { atEnd: 40 });
  assert.deepEqual([enough.short, enough.stops.length], [false, 1]);
});

test("says why there is no plan", () => {
  const why = (percent, ...stops) => whyNoPlan(upcoming(long(...stops), 0, percent, 29, 10), 690000, percent, 29, { ...levels, atStop: 10 });
  assert.deepEqual(why(75, stop("a", 250, 0.5), stop("b", 300, 0.5)), { kind: "start", need: 83, meters: 250000 });
  assert.deepEqual(why(100, stop("a", 100, 0.5), stop("b", 200, 0.5), stop("c", 600, 0.5)), { kind: "gap", from: 200000, to: 600000 });
  assert.deepEqual(why(100), { kind: "none" });
});

test("the price is the one at the time of arrival, charges made before included", () => {
  const night = { prices: [{ from: 0, price: 0.59 }, { from: 7200, price: 0.22 }], powerKw: 300, detourSeconds: 0 };
  const rows = upcoming({ stops: [{ ...night, id: "a", alongM: 100000 }, { ...night, id: "b", alongM: 180000 }], profile: [[0, 0], [360000, 14400]] }, 0, 60, 29, 15, 0);
  assert.deepEqual(rows.map((r) => r.price), [0.59, 0.22]);
  const first = { id: "a", meters: 100000, detourSeconds: 0, to: 100, spent: 3000 };
  const near = upcoming({ stops: [{ ...night, id: "a", alongM: 100000 }, { ...night, id: "b", alongM: 170000 }], profile: [[0, 0], [360000, 14400]] }, 0, 52, 29, 15, 0);
  const [, later] = afterPlan(near, { stops: [first] }, 29, 0);
  assert.deepEqual([near[1].price, later.price, later.wait, Math.round(later.recharged)], [0.59, 0.22, 3000, 80]);
});

test("francs are compared in euros but shown as they are", () => {
  const found = priceAt({ prices: [{ from: 0, price: 0.6, currency: "CHF" }], euros: 1.1 }, 0);
  assert.deepEqual([found.local, found.currency, found.price.toFixed(2)], [0.6, "CHF", "0.66"]);
  assert.equal(priceAt({ prices: [{ from: 0, price: null }] }, 0).price, null);
  assert.equal(priceAt({}, 0).price, null);
});

test("counts the fees of the charge, not those of a car left there or of a crowded site", () => {
  const row = { euros: 1, fees: [
    { kind: "flat", amount: 1, from: 0 }, { kind: "time", amount: 6, from: 45 }, { kind: "parking", amount: 60, from: 0 }, { kind: "busy", amount: 30, percent: 80 },
  ] };
  assert.equal(feesCost(row, 30), 1);
  assert.equal(feesCost(row, 65).toFixed(2), "3.00");
  assert.equal(feesCost({}, 65), 0);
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
  assert.ok(Math.abs(chargeSeconds(80, 100, 350) / 60 - 17.4) < 1); // measured
  assert.ok(Math.abs(chargeSeconds(40, 100, 100) / 60 - 38.4) < 3); // measured, at a charger giving about 100 kW
  assert.ok(chargeSeconds(80, 100, 350) > chargeSeconds(20, 50, 350));
  assert.ok(chargeSeconds(10, 80, 50) > 3600);
});

test("a cold battery charges more slowly, except at the end", () => {
  const minutes = (celsius, from, to) => chargeSeconds(from, to, 350, inWeather(celsius)) / 60;
  assert.ok(Math.abs(minutes(0, 40, 80) - 21) < 1.5); // measured
  assert.ok(minutes(0, 10, 80) > minutes(12, 10, 80) && minutes(12, 10, 80) > minutes(25, 10, 80));
  assert.equal(minutes(0, 80, 100), minutes(25, 80, 100));
  assert.equal(inWeather(null), inWeather(30));
});

test("sorts out what is out of reach and what is too far from the route", () => {
  const rows = upcoming(trip(stop("a", 10, 0.5), stop("far-off", 20, 0.4, 600), stop("b", 190, 0.5)), 0, 50, 29, 15);
  const found = sortOut(rows, 5);
  assert.deepEqual([found.reachable, found.later, found.hidden].map((l) => l.map((r) => r.id)), [["a"], ["b"], ["far-off"]]);
});

test("the battery to keep at a charger decides what is within reach", () => {
  const rows = upcoming(trip(stop("fine", 50, 0.5), stop("tight", 60, 0.3)), 0, 31, 29, 15);
  assert.deepEqual(sortOut(rows, 5).reachable.map((r) => [r.id, r.tight]), [["fine", false], ["tight", true]]);
  const far = upcoming(trip(stop("far", 95, 0.3)), 0, 31, 29, 15);
  assert.deepEqual(sortOut(far, 5).reachable, []);
});

test("by price: unknown ones last, out of order ones after", () => {
  const rows = upcoming(trip({ ...stop("broken", 60, 0.3), down: true }, stop("none", 5, null), stop("b", 10, 0.6), stop("a", 20, 0.5)), 0, 90, 29, 15);
  assert.deepEqual(byPrice(rows).map((r) => r.id), ["a", "b", "none", "broken"]);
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

test("around a time: that time, the closest ones when there is none, then one step further", () => {
  const min = 60000, quarter = { from: -15 * min, to: 15 * min };
  const there = aroundTime([-70 * min, 3 * min, 25 * min], quarter);
  assert.deepEqual([there.empty, there.from, there.to], [false, -15 * min, 15 * min]);
  assert.deepEqual([there.earlier, there.further], [-75 * min, 45 * min]); // as far as the next charger
  const none = aroundTime([-70 * min, -40 * min, 90 * min], quarter);
  assert.deepEqual([none.empty, none.from, none.to, none.further], [true, -45 * min, 95 * min, null]);
  const nothing = aroundTime([], quarter);
  assert.deepEqual([nothing.empty, nothing.earlier, nothing.further], [true, null, null]);
});

test("a stop is only exchanged for a charger between its neighbours, within reach on both sides", () => {
  const at = (id, km) => ({ id, meters: km * 1000, detourSeconds: 0 });
  const rows = [at("early", 50), at("one", 200), at("near", 230), at("far", 290), at("gone", 330), at("two", 450), at("late", 480)];
  const plan = { stops: [{ ...at("one", 200), to: 100 }, { ...at("two", 450), to: 100 }] };
  const ids = (number) => insteadOf(number, rows, plan, 600000, 100, 30, { atStop: 15, atEnd: 15, most: 100 }).map((row) => row.id);
  assert.deepEqual(ids(1), ["one", "near", "far"]); // from "early", "two" is too far; "gone" is out of reach
  assert.deepEqual(ids(2), ["gone", "two", "late"]);
});

test("a charger just below the level to keep is shown, and taken only when asked for", () => {
  const rows = upcoming(trip({ ...stop("one", 50, 0.5), powerKw: 300 }, { ...stop("two", 100, 0.5), powerKw: 300 }), 0, 40, 30, 15);
  assert.deepEqual(rows.map((row) => [row.id, row.low, row.tight]), [["one", false, false], ["two", true, true]]);
  const plan = (required) => planCharges(rows, 200000, 40, 30, { atStop: 15, atEnd: 15, most: 100, required })?.stops.map((s) => s.id);
  assert.deepEqual([plan([]), plan(["two"])], [["one"], ["two"]]);
});
