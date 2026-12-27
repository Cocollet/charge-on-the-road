// Keeps the page itself available without a connection. The trip is kept by the page (see app.js).
const CACHE = "shell-__VERSION__";
const SHARED = "/shared-text";
const SHELL = [
  "/", "/manifest.webmanifest", "/static/tokens.css", "/static/app.css", "/static/app.js", "/static/engine.js",
  "/static/icon.svg", "/static/fonts/inter-latin-400-normal.woff2", "/static/fonts/inter-latin-500-normal.woff2",
  "/static/fonts/inter-latin-600-normal.woff2", "/static/fonts/lora-latin-600-normal.woff2",
];
const THEME = ["/theme/tokens.css", "/theme/logo/favicon.svg", "/theme/mascots/hello.svg", "/theme/mascots/slow.svg"];

// A login page answers with a redirect: never keep it in place of the real file
const usable = (response) => response.ok && !response.redirected && response.type === "basic";

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await Promise.all(SHELL.map(async (path) => {
      const response = await fetch(path, { cache: "reload" });
      if (!usable(response)) throw new Error(`not cached: ${path}`);
      await cache.put(path, response);
    }));
    await Promise.all(THEME.map(async (path) => {
      const response = await fetch(path, { cache: "reload" }).catch(() => null);
      if (response && usable(response)) await cache.put(path, response);
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) if (name.startsWith("shell-") && name !== CACHE) await caches.delete(name);
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  if (event.request.method === "POST" && url.pathname === "/share") {
    event.respondWith(receive(event.request));
    return;
  }
  if (event.request.method !== "GET") return;
  if (event.request.mode === "navigate") {
    // The login must be able to answer: the network first, the kept page only without it
    if (url.pathname === "/") event.respondWith(page(event.request));
    return;
  }
  if (SHELL.includes(url.pathname) || THEME.includes(url.pathname)) {
    event.respondWith((async () => (await caches.match(url.pathname, { cacheName: CACHE })) || fetch(event.request))());
  }
});

async function page(request) {
  try {
    const response = await Promise.race([
      fetch(request),
      new Promise((_, reject) => { setTimeout(() => reject(new Error("slow")), 4000); }),
    ]);
    if (response.type === "opaqueredirect" || response.status < 500) return response;
  } catch { /* no connection */ }
  return (await caches.match("/", { cacheName: CACHE })) || fetch(request);
}

/** A place shared from another app: kept on the phone, never put in an address the servers would log. */
async function receive(request) {
  const form = await request.formData();
  const text = ["title", "text", "url"].map((name) => form.get(name) || "").filter(Boolean).join("\n");
  const cache = await caches.open("shared");
  await cache.put(SHARED, new Response(text));
  return Response.redirect("/?shared", 303);
}
