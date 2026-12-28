// Stands in for Google Maps in the tests: a flat projection, routes drawn in SVG.
(() => {
  const plain = (p) => ({ lat: typeof p.lat === "function" ? p.lat() : p.lat, lng: typeof p.lng === "function" ? p.lng() : p.lng });
  const svg = (tag) => document.createElementNS("http://www.w3.org/2000/svg", tag);

  class LatLng { constructor(lat, lng) { this.at = [lat, lng]; } lat() { return this.at[0]; } lng() { return this.at[1]; } }
  class LatLngBounds { constructor() { this.points = []; } extend(p) { this.points.push(plain(p)); } }

  class Map {
    constructor(element, { center, zoom }) {
      Object.assign(this, { element, zoom, center, handlers: {}, shown: new Set(), scale: 80 });
      this.svg = svg("svg");
      this.svg.style.cssText = "position:absolute;inset:0;width:100%;height:100%;fill:none";
      this.pane = document.createElement("div");
      this.pane.style.cssText = "position:absolute;left:0;top:0";
      const box = document.createElement("div");
      box.style.cssText = "position:absolute;inset:0;overflow:hidden";
      box.append(this.svg, this.pane);
      element.append(box);
      box.addEventListener("click", () => (this.handlers.click || []).forEach((run) => run()));
    }
    addListener(name, run) { (this.handlers[name] ||= []).push(run); }
    getZoom() { return this.zoom; }
    setZoom(zoom) {
      this.scale *= 2 ** (zoom - this.zoom);
      this.zoom = zoom;
      (this.handlers.zoom_changed || []).forEach((run) => run());
      this.draw();
    }
    setCenter(center) { Object.assign(this, { center, middle: null }); this.draw(); }
    draw() { for (const item of this.shown) item.draw(); }
    pixel(p) {
      const { width, height } = this.element.getBoundingClientRect(), middle = this.middle ?? { x: width / 2, y: height / 2 };
      return { x: middle.x + (p.lng - this.center.lng) * this.scale * 0.68, y: middle.y - (p.lat - this.center.lat) * this.scale };
    }
    panBy(x, y) {
      const { width, height } = this.element.getBoundingClientRect(), middle = this.middle ?? { x: width / 2, y: height / 2 };
      this.middle = { x: middle.x - x, y: middle.y - y };
      this.draw();
    }
    fitBounds({ points }, pad) {
      const lat = points.map((p) => p.lat), lng = points.map((p) => p.lng), size = this.element.getBoundingClientRect();
      const width = size.width - pad.left - pad.right, height = size.height - pad.top - pad.bottom;
      const [south, north, west, east] = [Math.min(...lat), Math.max(...lat), Math.min(...lng), Math.max(...lng)];
      this.center = { lat: (south + north) / 2, lng: (west + east) / 2 };
      this.scale = Math.min(height / (north - south), width / ((east - west) * 0.68));
      this.middle = { x: pad.left + width / 2, y: pad.top + height / 2 };
      this.zoom = 6;
      (this.handlers.zoom_changed || []).forEach((run) => run());
      this.draw();
    }
  }

  class Polyline {
    constructor(options) {
      Object.assign(this, { options, map: options.map, element: svg("polyline") });
      this.element.style.pointerEvents = options.clickable === false ? "none" : "stroke";
      this.map.shown.add(this);
      this.draw();
      const lines = [...this.map.shown].filter((item) => item instanceof Polyline);
      this.map.svg.append(...lines.sort((a, b) => a.options.zIndex - b.options.zIndex).map((line) => line.element));
    }
    draw() {
      const { path, strokeOpacity, strokeColor, strokeWeight } = this.options;
      this.element.setAttribute("points", path.map((p) => this.map.pixel(p)).map(({ x, y }) => `${x},${y}`).join(" "));
      this.element.setAttribute("stroke", strokeOpacity === 0 ? "transparent" : strokeColor);
      this.element.setAttribute("stroke-width", strokeWeight);
    }
    addListener(name, run) { this.element.addEventListener(name, (event) => { event.stopPropagation(); run(); }); }
    setMap() { this.element.remove(); this.map.shown.delete(this); }
  }

  class OverlayView {
    static preventMapHitsAndGesturesFrom() {}
    setMap(map) {
      if (map) {
        this.map = map;
        map.shown.add(this);
        setTimeout(() => { if (this.map) { this.ready = true; this.onAdd(); this.draw(); } });
      } else {
        this.map?.shown.delete(this);
        this.map = null;
        if (this.ready) this.onRemove();
      }
    }
    getPanes() { return { floatPane: this.map.pane }; }
    getProjection() {
      if (!this.ready || !this.map) return undefined;
      const pixel = (p) => this.map.pixel(plain(p));
      return { fromLatLngToDivPixel: pixel, fromLatLngToContainerPixel: pixel };
    }
  }

  window.google = { maps: { Map, Polyline, OverlayView, LatLng, LatLngBounds } };
  window.cotrMapReady();
})();
