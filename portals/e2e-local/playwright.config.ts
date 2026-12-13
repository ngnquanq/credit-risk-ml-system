import { existsSync } from "node:fs";
import { defineConfig, devices, webkit } from "@playwright/test";

/** Safari's engine, only when installed (`npx playwright install webkit`); nothing is downloaded otherwise. */
const hasWebkit = (() => {
  try {
    return existsSync(webkit.executablePath());
  } catch {
    return false;
  }
})();

/**
 * E2E on the local UI stack (scripts/local/README.md): Keycloak, PostgreSQL, Redis, the API on :8000,
 * the staff portal on :3002 and the applicant portal on :3001 must be running.
 * Uses the installed Google Chrome (no browser download); adds an iPhone/WebKit run when WebKit is installed.
 * Demo data is reset before each run.
 *
 *   cd portals && pnpm e2e:local
 */
export default defineConfig({
  testDir: ".",
  globalSetup: "./global-setup.ts",
  workers: 1,
  timeout: 60_000,
  reporter: [["list"]],
  use: { channel: "chrome", headless: true, trace: "retain-on-failure" },
  projects: [
    { name: "staff", testMatch: "staff.spec.ts", use: { ...devices["Desktop Chrome"], channel: "chrome", baseURL: "http://localhost:3002" } },
    { name: "applicant-desktop", testMatch: "applicant.spec.ts", use: { ...devices["Desktop Chrome"], channel: "chrome", baseURL: "http://localhost:3001" } },
    // iPhone 14 screen, touch and user agent, rendered by Chrome.
    { name: "applicant-phone", testMatch: "applicant.spec.ts",
      use: { ...devices["iPhone 14"], browserName: "chromium", channel: "chrome", baseURL: "http://localhost:3001" } },
    ...(hasWebkit
      ? [{ name: "applicant-iphone-webkit", testMatch: "applicant.spec.ts",
           use: { ...devices["iPhone 14"], channel: undefined, baseURL: "http://localhost:3001" } }]
      : []),
  ],
});
