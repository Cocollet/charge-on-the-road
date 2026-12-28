// The map: Google's, because the routes come from Google. Loaded only when a key is set.

let loading = null;

export function loadGoogle(key) {
  loading ??= new Promise((resolve, reject) => {
    window.cotrMapReady = resolve;
    window.gm_authFailure = () => window.dispatchEvent(new Event("map-refused"));
    const script = document.createElement("script");
    const query = new URLSearchParams({ key, v: "quarterly", language: "fr", loading: "async", callback: "cotrMapReady" });
    script.src = `https://maps.googleapis.com/maps/api/js?${query}`;
    script.async = true;
    script.onerror = () => { loading = null; script.remove(); reject(new Error("map")); };
    document.head.append(script);
  });
  return loading;
}

const CLOSE_ZOOM = 12;
const NEAR_ZOOM = 9; // from here, every charger shows its price

export class TripMap {
  /** `on`: {route(index), stop(id), empty()} */
  constructor(element, on, dark) {
    const maps = window.google.maps;
    this.element = element;
    this.on = on;
    this.map = new maps.Map(element, {
      center: { lat: 46.8, lng: 4.5 }, zoom: 6, isFractionalZoomEnabled: true, disableDefaultUI: true, gestureHandling: "greedy",
      zoomControl: matchMedia("(min-width: 900px)").matches, clickableIcons: false, colorScheme: dark ? "DARK" : "LIGHT",
    });
    this.map.addListener("click", () => on.empty());
    this.map.addListener("zoom_changed", () => element.classList.toggle("near", this.map.getZoom() >= NEAR_ZOOM));
    this.lines = [];
    this.pins = new Map();
    this.style = getComputedStyle(document.documentElement);
    this.Pin = pinClass(maps);
  }

  /** routes: [{points, label, name}], chosen: index */
  drawRoutes(routes, chosen) {
    const drawing = JSON.stringify([chosen, routes.map((route) => [route.label, route.points.length, route.points[0]])]);
    if (drawing === this.drawing) return;
    this.drawing = drawing;
    const maps = window.google.maps;
    for (const line of this.lines) line.setMap(null);
    this.lines = [];
    const color = (name) => this.style.getPropertyValue(name).trim();
    routes.forEach((route, index) => {
      const path = route.points.map(([lat, lng]) => ({ lat, lng }));
      const selected = index === chosen;
      const drawn = { path, map: this.map, zIndex: selected ? 3 : 1, clickable: false,
        strokeColor: color(selected ? "--cc-amber" : "--cc-text-muted"), strokeWeight: selected ? 6 : 4 };
      // A finger needs more than the width of the line
      const touch = new maps.Polyline({ path, map: this.map, zIndex: selected ? 2 : 4, strokeOpacity: 0, strokeWeight: 30 });
      touch.addListener("click", () => this.on.route(index));
      this.lines.push(new maps.Polyline(drawn), touch);
    });
    this.setPins("route", routes.length < 2 ? [] : routes.map((route, index) => ({
      id: String(index), at: apart(routes, index), text: route.label, title: `Parcours ${route.name}, ${route.label}`,
      kind: index === chosen ? "route chosen" : "route", click: () => this.on.route(index), dot: false,
    })));
  }

  /** stops: [{id, lat, lng, text, title, kind}] */
  drawStops(stops) {
    this.setPins("stop", stops.map((stop) => ({
      ...stop, at: [stop.lat, stop.lng], dot: true, click: () => this.on.stop(stop.id),
    })));
  }

  drawEnds(start, end) {
    this.setPins("end", [start && { id: "start", at: start, kind: "end", dot: true }, { id: "end", at: end, kind: "end", dot: true }].filter(Boolean));
  }

  drawMe(position) {
    this.setPins("me", position ? [{ id: "me", at: [position.lat, position.lng], kind: "me", dot: true }] : []);
  }

  fit(points, padding) {
    const bounds = new window.google.maps.LatLngBounds();
    for (const [lat, lng] of points) bounds.extend({ lat, lng });
    this.map.fitBounds(bounds, padding);
  }

  /** Close enough to see where a charger is, in the middle of what is left of the map. */
  approach({ lat, lng }, { top, bottom, left, right }) {
    this.map.setZoom(Math.max(this.map.getZoom(), CLOSE_ZOOM));
    this.map.setCenter({ lat, lng });
    this.map.panBy((right - left) / 2, (bottom - top) / 2);
  }

  /** Moves the map only when this charger is hidden, by its edge or under the sheet. */
  reveal(id, { top, bottom, left, right }) {
    const pin = this.pins.get(`stop:${id}`), { offsetWidth: width, offsetHeight: height } = this.element;
    const at = pin?.getProjection?.()?.fromLatLngToContainerPixel(new window.google.maps.LatLng(...pin.details.at));
    if (!at || (at.x >= left && at.x <= width - right && at.y >= top && at.y <= height - bottom)) return;
    this.map.panBy(at.x - (left + width - right) / 2, at.y - (top + height - bottom) / 2);
  }

  setPins(family, wanted) {
    const kept = new Set(wanted.map((pin) => `${family}:${pin.id}`));
    for (const [key, pin] of this.pins) {
      if (key.startsWith(`${family}:`) && !kept.has(key)) { pin.setMap(null); this.pins.delete(key); }
    }
    for (const details of wanted) {
      const key = `${family}:${details.id}`;
      if (!this.pins.has(key)) {
        const pin = new this.Pin(this.map);
        this.pins.set(key, pin);
      }
      this.pins.get(key).update(details);
    }
  }
}

/** The point of a route furthest from the others: where its label is not ambiguous. */
function apart(routes, index) {
  const points = routes[index].points, others = routes.filter((_, i) => i !== index).flatMap((route) => route.points);
  const step = Math.max(1, Math.floor(points.length / 60)), thin = Math.max(1, Math.floor(others.length / 200));
  let best = points[Math.floor(points.length / 2)], most = -1;
  for (let i = 0; i < points.length; i += step) {
    let nearest = Infinity;
    for (let j = 0; j < others.length; j += thin) {
      nearest = Math.min(nearest, (points[i][0] - others[j][0]) ** 2 + ((points[i][1] - others[j][1]) * 0.68) ** 2);
    }
    if (nearest > most) { most = nearest; best = points[i]; }
  }
  return best;
}

function pinClass(maps) {
  return class Pin extends maps.OverlayView {
    constructor(map) {
      super();
      this.element = document.createElement("button");
      this.element.type = "button";
      this.element.addEventListener("click", (event) => { event.stopPropagation(); this.details.click?.(); });
      maps.OverlayView.preventMapHitsAndGesturesFrom(this.element);
      this.setMap(map);
    }

    update(details) {
      this.details = details;
      this.element.className = `pin ${details.kind || ""}`;
      this.element.disabled = !details.click;
      this.element.setAttribute("aria-label", details.title || "");
      const parts = [];
      if (details.dot) parts.push(document.createElement("i"));
      if (details.text) { const label = document.createElement("b"); label.textContent = details.text; parts.push(label); }
      this.element.replaceChildren(...parts);
      this.element.style.zIndex = /picked/.test(details.kind) ? 5 : /planned/.test(details.kind) ? 4 : /chosen|me/.test(details.kind) ? 3 : 1;
      this.draw();
    }

    onAdd() { this.getPanes().floatPane.append(this.element); }

    draw() {
      const place = this.getProjection?.()?.fromLatLngToDivPixel(new maps.LatLng(this.details?.at[0] ?? 0, this.details?.at[1] ?? 0));
      if (!place || !this.details) return;
      this.element.style.left = `${place.x}px`;
      this.element.style.top = `${place.y}px`;
    }

    onRemove() { this.element.remove(); }
  };
}
