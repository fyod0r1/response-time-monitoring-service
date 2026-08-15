import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "e2e-tests",
  workers: 1,
  fullyParallel: false,
  timeout: 30_000,
  expect: { timeout: 7_000 },
  use: {
    baseURL: process.env.E2E_BASE_URL || "http://127.0.0.1:8000",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "firefox", grepInvert: /@chromium-only/, use: { ...devices["Desktop Firefox"] } },
    { name: "webkit", grepInvert: /@chromium-only/, use: { ...devices["Desktop Safari"] } },
  ],
});
