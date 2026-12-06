// DustTrace officer app: lets /officer open on a phone with no signal. It keeps only the page and the files the page
// runs on (the page fills the cache, components/OfficerApp.tsx); outcomes wait in IndexedDB, not here. The page is
// fetched from the network first, so an officer with signal always gets today's list; the copy answers only when
// the network can't. Its scope is the whole site only so that the map's worker script (/maplibre/…) can come from the
// copy too; every other page and request passes straight to the network.
const CACHE = "dusttrace-officer";

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

// Network first; keep a copy of a good answer, which answers when the network can't.
function networkFirst(event, key) {
  event.respondWith(fetch(event.request).then((res) => {
    if (res.ok) {
      const copy = res.clone();
      event.waitUntil(caches.open(CACHE).then((c) => c.put(key, copy)));
    }
    return res;
  }).catch(() => caches.match(key, { ignoreVary: true }).then((hit) => hit ?? Response.error())));
}

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (req.mode === "navigate" && url.pathname === "/officer") return networkFirst(event, "/officer");
  if (url.pathname.startsWith("/maplibre/")) return networkFirst(event, url.pathname);
  // Build files carry a hash in their name, so a kept copy is always the right one.
  if (url.pathname.startsWith("/_next/static/")) event.respondWith(caches.match(req, { ignoreVary: true }).then((hit) => hit ?? fetch(req)));
});
