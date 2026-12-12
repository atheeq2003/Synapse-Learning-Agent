# Browser tests

Setup for a running API and a production build is in the repository README, under "First-time
local setup, the worker and browser tests". Run everything with `npm run e2e`, or one file with
`npx playwright test e2e/map.spec.ts`.

## Specs that stub the API

Some specs sign in for real (`auth`, `sessions`, `usage`, `banner`, `new-topic`). The others fake
the whole API so a page's behaviour is tested without a model, an account or a database:
`map`, `map-keyboard`, `map-list`, `check`, `quick-check`, `explain-back`, `probe`, `tutor`, `topics`, `dashboard`, `memory`, `score`, `delete-account`, `toast`, `command-palette`, `accessibility` and `surface-states`. They all import `test` and
`expect` from [fixtures.ts](fixtures.ts) instead of `@playwright/test`.

The fixture runs for every test in those specs, with no setup:

- **Safe defaults.** Every `/v1` call a signed-in page makes on load has an answer: `me`,
  `instance`, `status`, `usage`, `sessions`, the topic list, the memory list, the probe offer, a concept's tutor thread, a thread, and
  a map stream that holds one topic node and finishes. Browser preflight requests are answered too.
- **Overrides.** A spec replaces any route with `api.route("/topics/*/probe", handler)` or
  `api.json("/status", body, status)`; paths are relative to `/v1` and may use `*`. Plain
  `page.route("**/v1/...", handler)` works the same way. The newest route wins, so an override
  always beats a default. In a handler, `route.fallback()` hands the request to the next route.
- **Unstubbed calls fail the test.** A `/v1` request that no default or override answers gets a
  599 response and is listed in `api.unstubbed`. When the test ends it fails and names the
  requests ("METHOD /path"). Add a stub for it, or fix the page if it should not have asked.

`cors(route)` gives the headers a hand-written answer needs, because the page and the API are on
different origins. Use it when a handler calls `route.fulfill` itself and the page reads headers
such as `Retry-After`.

## Browsers and accessibility

`playwright.config.ts` runs each spec in Chromium, Firefox, WebKit and Microsoft Edge (the `edge` project uses the
`msedge` channel). `accessibility.spec.ts` checks every non-map surface with axe (WCAG 2.1 AA), 44px touch
targets on a phone, reflow at 200% zoom, and the four layout breakpoints. `surface-states.spec.ts` covers the
tutor, the know check and Settings in their 500, 429 and 404 states, with axe in both colour schemes. The shared
axe and target helpers live in [a11y.ts](a11y.ts). CI runs `web-axe` and one `web-e2e`
leg per browser.

## Waiting

Wait on a condition, never on time. If a page moves through a short state (for example
"Reconnecting…"), hold the next response in the stub until the test has seen the state, then
release it. `map.spec.ts` does this for the dropped stream.
