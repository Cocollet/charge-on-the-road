import assert from "node:assert/strict";
import { test } from "node:test";

import { access, availability, availabilityDetail, difference, feeTexts, moment, reasonText } from "../../chargeontheroad/static/text.js";

const plain = (text) => text.replaceAll("\u00a0", " ");

test("a detour that was not measured never passes for none", () => {
  assert.equal(plain(access({ detourSeconds: 60, measured: false })), "détour ~+1 min");
  assert.equal(plain(access({ detourSeconds: 60, measured: true })), "sur la route");
  assert.equal(plain(access({ detourSeconds: 90, measured: false, onServiceArea: true })), "sur la route");
  assert.equal(plain(access({ detourSeconds: 600, measured: true, onServiceArea: true })), "détour +10 min");
});

test("free points, full, out of order or not known", () => {
  const say = (status) => { const { text, bad } = availability({ points: 8 }, status); return [plain(text), bad]; };
  assert.deepEqual(say({ free: 5, busy: 3, down: 0, unknown: 0 }), ["5/8 libres", false]);
  assert.deepEqual(say({ free: 0, busy: 8, down: 0, unknown: 0 }), ["0/8 libre", true]);
  assert.deepEqual(say({ free: 0, busy: 7, down: 0, unknown: 1 }), ["0/8 libre", false]);
  assert.deepEqual(say({ free: 0, busy: 0, down: 8, unknown: 0 }), ["hors service", true]);
  assert.deepEqual(say(undefined), ["8 points", false]);
  const at = "2027-01-04T10:00:00Z";
  assert.equal(plain(availabilityDetail({ free: 1, busy: 2, down: 1, unknown: 0, at }, Date.parse(at) + 180000)),
    "En ce moment : 1 libre, 2 occupés, 1 en panne, lu il y a 3 min");
});

test("fees are told per minute, the way they are read at the charger", () => {
  const texts = feeTexts({ currency: "EUR", fees: [
    { kind: "flat", amount: 1, from: 0 }, { kind: "time", amount: 6, from: 45 }, { kind: "parking", amount: 12, from: 0 }, { kind: "busy", amount: 30, from: 0, percent: 80 },
  ] }).map(plain);
  assert.deepEqual(texts, [
    "+ 1,00 € par recharge", "+ 0,10 € par minute après 45 min", "0,20 € par minute si la voiture reste branchée une fois chargée",
    "0,50 € par minute au-dessus de 80 % quand la station est presque pleine",
  ]);
});

test("the reason why a trip cannot be planned", () => {
  assert.equal(plain(reasonText({ kind: "start", need: 83, meters: 253000 })), "Première borne à 253 km, il faut 83 % au départ");
  assert.equal(plain(reasonText({ kind: "start", need: 120, meters: 380000 })), "Première borne à 380 km, hors d’atteinte même à 100 %");
  assert.equal(plain(reasonText({ kind: "gap", from: 100000, to: 420000 })), "Aucune borne connue entre 100 km et 420 km");
});

test("what another plan changes", () => {
  const plan = (seconds, cost, unknownPrices = 0, arrival = 60) => ({ seconds, cost, unknownPrices, arrival });
  assert.equal(plain(difference(plan(3720, 40), plan(3000, 46))), "+12 min, −6 €");
  assert.equal(plain(difference(plan(3000, 0, 1), plan(3600, 46))), "−10 min");
  assert.equal(plain(difference(plan(3600, 40, 0, 45), plan(3000, 40))), "+10 min, 45 % à l’arrivée au lieu de 60 %");
  assert.equal(difference(plan(3000, 40), plan(3000, 40)), "même durée, même coût");
});

test("a departure today, tomorrow or later", () => {
  const now = new Date(2027, 0, 4, 22).getTime();
  assert.equal(moment(new Date(2027, 0, 4, 23, 30).getTime(), now), "23:30");
  assert.equal(moment(new Date(2027, 0, 5, 8, 30).getTime(), now), "demain 08:30");
  assert.match(moment(new Date(2027, 0, 8, 8, 30).getTime(), now), /ven.*8.*08:30/);
});
