
const CACHE_NAME = "forex-ai-pro-v5-cache";

const APP_FILES = [
  "/",
  "/login",
  "/manifest.json"
];

// Install service worker
self.addEventListener("install", event => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(async cache => {
      await Promise.all(
        APP_FILES.map(async file => {
          try {
            const response = await fetch(file, {
              cache: "reload"
            });

            if (response.ok) {
              await cache.put(file, response);
            }
          } catch (error) {
            console.warn("Could not cache:", file);
          }
        })
      );
    })
  );

  self.skipWaiting();
});

// Activate service worker
self.addEventListener("activate", event => {
  event.waitUntil(
    caches.keys().then(keys =>
      Promise.all(
        keys
          .filter(key => key !== CACHE_NAME)
          .map(key => caches.delete(key))
      )
    ).then(() => self.clients.claim())
  );
});

// Handle network requests
self.addEventListener("fetch", event => {

  const request = event.request;

  if (request.method !== "GET") return;

  const url = new URL(request.url);

  if (url.origin !== self.location.origin) return;

  // Do not cache login, admin or account-related pages
  const restrictedPaths = [
    "/login",
    "/logout",
    "/admin",
    "/users",
    "/dashboard",
    "/scanner",
    "/early-entry",
    "/notifications"
  ];

  if (
    restrictedPaths.some(path =>
      url.pathname === path ||
      url.pathname.startsWith(path + "/")
    )
  ) {
    event.respondWith(fetch(request));
    return;
  }

  // Network first, cache fallback
  event.respondWith(
    fetch(request)
      .then(response => {

        if (
          response.ok &&
          response.type === "basic"
        ) {
          const copy = response.clone();

          caches.open(CACHE_NAME).then(cache => {
            cache.put(request, copy);
          });
        }

        return response;
      })
      .catch(async () => {

        const cached = await caches.match(request);

        if (cached) return cached;

        if (request.mode === "navigate") {
          return new Response(
            "You are offline. Please reconnect to use FOREX AI PRO.",
            {
              status: 503,
              headers: {
                "Content-Type": "text/plain; charset=utf-8"
              }
            }
          );
        }

        return new Response("Offline", {
          status: 503
        });

      })
  );

});
