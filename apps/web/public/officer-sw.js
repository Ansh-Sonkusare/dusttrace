// DustTrace officer app: lets /officer open on a phone with no signal. The page always comes from the network; only
// when the network can't answer does the copy the page keeps for its ward answer (components/OfficerApp.tsx fills the
// cache). That copy holds public site names and places only, because anyone holding the phone can open it without the
// password. Outcomes wait in IndexedDB, not here. Its scope is the whole site only so that the map's worker script
// (/maplibre/…) can come from the cache too; every other page and request passes straight to the network.
const CACHE = "dusttrace-officer-2";

self.addEventListener("install", () => self.skipWaiting());
// Drop earlier caches: the first version kept the whole page, notes included.
self.addEventListener("activate", (event) => event.waitUntil(
  caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim())));

const fromCache = (key) => caches.match(key, { ignoreVary: true }).then((hit) => hit ?? Response.error());

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || url.origin !== self.location.origin) return;
  if (req.mode === "navigate" && url.pathname === "/officer") {
    // The copy for the ward asked for, or for the ward seen last when none is asked for; never another ward's.
    const ward = url.searchParams.get("ward");
    event.respondWith(fetch(req).catch(() => fromCache(ward ? `/officer?ward=${encodeURIComponent(ward)}` : "/officer")));
    return;
  }
  if (url.pathname.startsWith("/maplibre/")) {
    event.respondWith(fetch(req).then((res) => {
      if (res.ok) {
        const copy = res.clone();
        event.waitUntil(caches.open(CACHE).then((c) => c.put(url.pathname, copy)));
      }
      return res;
    }).catch(() => fromCache(url.pathname)));
    return;
  }
  // Build files carry a hash in their name, so a kept copy is always the right one.
  if (url.pathname.startsWith("/_next/static/")) event.respondWith(caches.match(req, { ignoreVary: true }).then((hit) => hit ?? fetch(req)));
});
