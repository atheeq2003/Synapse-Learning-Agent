import { defineConfig, devices } from "@playwright/test";

// The API (with Postgres and Redis) must already be running, with FEATURE_EMAIL off so that new
// accounts count as confirmed and WEB_BASE_URL set to this web origin. See the e2e job in
// .github/workflows/ci.yml. The web app is built with NEXT_PUBLIC_API_BASE_URL pointing at it.
const WEB_URL = process.env.E2E_WEB_URL ?? "http://localhost:3000";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["list"]] : "list",
  use: { baseURL: WEB_URL, trace: "retain-on-failure" },
  // Each browser the product supports. CI runs one project per job (see the web-e2e matrix in ci.yml); Edge is
  // the Chromium engine on the msedge channel, so it needs Microsoft Edge installed.
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "firefox", use: { ...devices["Desktop Firefox"] } },
    { name: "webkit", use: { ...devices["Desktop Safari"] } },
    { name: "edge", use: { ...devices["Desktop Edge"], channel: "msedge" } },
  ],
  webServer: {
    command: "npm run start",
    url: WEB_URL,
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
});
