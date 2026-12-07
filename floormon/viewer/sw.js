/**
 * sw.js — service worker (T-76).  Keeps only the static files of the viewer so that the page opens when the network is slow or gone.
 * Network first: a new file is used as soon as the server has it; the kept copy is used only when the network fails.
 * It never answers for the API, the approval pages or the sign-in (see pwa-rules.js).  Without a service worker the site works as before.
 */
"use strict";
importScripts("pwa-rules.js");
const { CACHE, SHELL, keepable } = self.PwaRules;

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    for (const file of SHELL) {
      try { await cache.add(new Request(file, { cache: "reload" })); } catch (e) { /* one file missing must not stop the install */ }
    }
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const name of await caches.keys()) {
      if (name.startsWith("vissanix-") && name !== CACHE) await caches.delete(name);
    }
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (!keepable(request.url, request.method, self.location.origin)) return;     // not ours to answer: the browser does what it always did
  event.respondWith((async () => {
    try {
      const fresh = await fetch(request);
      if (fresh.ok && fresh.type === "basic") {
        const cache = await caches.open(CACHE);
        await cache.put(request, fresh.clone());
      }
      return fresh;
    } catch (err) {
      const kept = await caches.match(request);
      if (kept) return kept;
      throw err;
    }
  })());
});

self.addEventListener("message", (event) => {
  if (event.data === "logout") {                                            // nothing personal is kept, but a sign-out starts from empty anyway
    event.waitUntil(caches.delete(CACHE));
  }
});
