const CACHE = "descendants-v2";
const SHELL = ["./", "index.html", "data.js", "seasons.js", "history.js",
  "manifest.webmanifest", "icon.png"];
self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  if (e.request.method !== "GET") return;
  e.respondWith(caches.open(CACHE).then(async (cache) => {
    const cached = await cache.match(e.request, { ignoreSearch: true });
    const network = fetch(e.request).then((res) => {
      if (res.ok && new URL(e.request.url).origin === location.origin)
        cache.put(e.request, res.clone());
      return res;
    }).catch(() => cached);
    const path = new URL(e.request.url).pathname;
    const networkFirst = /\/(data|seasons|history)\.js$/.test(path) ||
      path.endsWith("/") || path.endsWith("index.html");
    return networkFirst ? network : (cached || network);
  }));
});
