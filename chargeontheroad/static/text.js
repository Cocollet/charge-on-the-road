// The words and figures shown, in French. No page here, so that they can be tested alone.

const NBSP = "\u00a0";
const SYMBOLS = { EUR: "€", CHF: "CHF" };

export const plural = (count, one, many) => `${count}${NBSP}${count > 1 ? many : one}`;
export const percent = (value) => `${Math.round(value)}${NBSP}%`;
export const money = (amount, currency = "EUR") => `${amount.toFixed(2).replace(".", ",")}${NBSP}${SYMBOLS[currency] ?? currency}`;
export const title = (stop) => (stop.name.toLowerCase() === stop.network.toLowerCase() ? stop.network : `${stop.network}, ${stop.name}`);
export const clock = (time) => new Date(time).toLocaleTimeString("fr-CH", { hour: "2-digit", minute: "2-digit" });

export function kilometres(meters) {
  const km = meters / 1000;
  return km < 10 ? `${km.toFixed(1).replace(".", ",")}${NBSP}km` : `${Math.round(km)}${NBSP}km`;
}

export function duration(seconds) {
  const minutes = Math.max(1, Math.round(seconds / 60));
  return minutes < 60 ? `${minutes}${NBSP}min` : `${Math.floor(minutes / 60)}${NBSP}h${NBSP}${String(minutes % 60).padStart(2, "0")}`;
}

export function age(ms) {
  const minutes = Math.round(ms / 60000);
  if (minutes < 1) return "à l’instant";
  if (minutes < 60) return `il y a ${minutes}${NBSP}min`;
  return minutes < 48 * 60 ? `il y a ${Math.round(minutes / 60)}${NBSP}h` : `il y a ${Math.round(minutes / 1440)}${NBSP}j`;
}

/** « 08:30 » today, « demain 08:30 », « jeu. 31 déc. 08:30 ». */
export function moment(time, now = Date.now()) {
  const day = (t) => new Date(t).setHours(0, 0, 0, 0);
  const days = Math.round((day(time) - day(now)) / 86400000);
  if (days <= 0) return clock(time);
  if (days === 1) return `demain ${clock(time)}`;
  return `${new Date(time).toLocaleDateString("fr-CH", { weekday: "short", day: "numeric", month: "short" }).replace(",", "")} ${clock(time)}`;
}

export function access(stop) {
  const minutes = Math.round(stop.detourSeconds / 60);
  if (stop.onServiceArea ? minutes <= 3 : stop.measured && minutes <= 1) return "sur la route";
  return `détour ${stop.measured ? "" : "~"}+${minutes}${NBSP}min`;
}

/** « 5/8 libres », or the number of points when nobody says how many are free. */
export function availability(stop, status) {
  if (!status) return { text: plural(stop.points, "point", "points"), bad: false };
  const { free, busy, down, unknown } = status, total = free + busy + down + unknown;
  if (!free && !busy && !unknown) return { text: "hors service", bad: true };
  if (!free && !busy) return { text: plural(stop.points, "point", "points"), bad: false };
  return { text: `${free}/${total}${NBSP}${free > 1 ? "libres" : "libre"}`, bad: free === 0 && !unknown };
}

export function availabilityDetail({ free, busy, down, unknown, at }, now = Date.now()) {
  const parts = [
    `${free}${NBSP}${free > 1 ? "libres" : "libre"}`,
    busy && plural(busy, "occupé", "occupés"), down && `${down}${NBSP}en panne`, unknown && plural(unknown, "inconnu", "inconnus"),
  ].filter(Boolean);
  return `En ce moment : ${parts.join(", ")}, lu ${age(now - Date.parse(at))}`;
}

/** Each fee in words: they are per hour in the open data, per minute at the charger. */
export function feeTexts(row) {
  return row.fees.map((fee) => {
    const amount = `${money(fee.kind === "flat" ? fee.amount : fee.amount / 60, row.currency)}`;
    const after = fee.from ? ` après ${fee.from}${NBSP}min` : "";
    if (fee.kind === "flat") return `+ ${amount} par recharge`;
    if (fee.kind === "time") return `+ ${amount} par minute${after || " branchée"}`;
    if (fee.kind === "parking") return `${amount} par minute si la voiture reste branchée une fois chargée${after && `, ${after.trim()}`}`;
    return `${amount} par minute${fee.percent ? ` au-dessus de ${percent(fee.percent)}` : ""} quand la station est presque pleine`;
  }).filter((text, i, all) => all.indexOf(text) === i);
}

/** Why no plan is possible. `driving`: the battery is the one of now, not the one of the departure. */
export function reasonText(why, driving = false) {
  if (!why || why.kind === "none") return "Aucune borne connue sur ce trajet";
  if (why.kind === "mine") return "Impossible avec les arrêts choisis";
  if (why.kind === "gap") return `Aucune borne connue entre ${kilometres(why.from)} et ${kilometres(why.to)}`;
  const need = why.need > 100 ? "hors d’atteinte même à 100 %" : `il faut ${percent(why.need)} ${driving ? "maintenant" : "au départ"}`;
  return `Première borne à ${kilometres(why.meters)}, ${need}`;
}

/** What another plan changes: « +12 min, −6 €, 40 % à l’arrivée au lieu de 63 % ». */
export function difference(plan, before) {
  const minutes = Math.round((plan.seconds - before.seconds) / 60), euros = Math.round(plan.cost - before.cost);
  const signed = (value, unit) => `${value > 0 ? "+" : "−"}${Math.abs(value)}${NBSP}${unit}`;
  const parts = [minutes && signed(minutes, "min"), !plan.unknownPrices && !before.unknownPrices && euros && signed(euros, "€"),
    Math.abs(plan.arrival - before.arrival) >= 5 && `${percent(plan.arrival)} à l’arrivée au lieu de ${percent(before.arrival)}`].filter(Boolean);
  return parts.join(", ") || "même durée, même coût";
}
