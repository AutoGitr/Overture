import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./src/test/oidc",
  // The tests reset one shared identity provider, so they run in order.
  workers: 1,
  forbidOnly: !!process.env.CI,
  retries: 0,
  reporter: process.env.CI ? [["github"], ["list"]] : "list",
  timeout: 30_000,
  expect: { timeout: 5000 },
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://127.0.0.1:8697",
    actionTimeout: 10_000,
    navigationTimeout: 15_000,
    locale: "en-US",
    timezoneId: "UTC",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    serviceWorkers: "allow",
  },
  webServer: {
    command:
      "uv run --project .. --locked uvicorn tests.helpers.oidc_browser_server:app --app-dir .. --host 127.0.0.1 --port 8697 --no-access-log",
    url: "http://127.0.0.1:8697/api/auth/me",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
