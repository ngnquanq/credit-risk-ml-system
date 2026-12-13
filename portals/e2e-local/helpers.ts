import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, type Page } from "@playwright/test";

const REPO = resolve(__dirname, "../..");

/** Passwords come from the git-ignored file written by scripts/local/generate.py. */
export function password(username: string): string {
  const file = resolve(REPO, "scripts/local/.generated/credentials.txt");
  const line = readFileSync(file, "utf8")
    .split("\n")
    .map((l) => l.trim().split(/\s+/))
    .find(([user]) => user === username);
  if (!line?.[1]) throw new Error(`No local password for ${username}; run make local-ui-up`);
  return line[1];
}

export function resetDemoData(): void {
  execFileSync(resolve(REPO, "scripts/local/reset_demo.sh"), { stdio: "inherit" });
}

/** Open a portal page; sign in through Keycloak when redirected there. */
export async function signInAt(page: Page, path: string, username: string): Promise<void> {
  await page.goto(path);
  await completeSignIn(page, username);
}

/** Finish a sign-in that a click already started (e.g. "Bắt đầu hồ sơ" on the public home page). */
export async function completeSignIn(page: Page, username: string): Promise<void> {
  await page.waitForLoadState();
  if (page.url().startsWith("http://localhost:8180/")) {
    // Keycloak's form ids are stable across locales (the customers realm defaults to Vietnamese).
    await page.locator("#username").fill(username);
    await page.locator("#password").fill(password(username));
    await page.locator("#kc-login").click();
    await page.waitForURL((url) => url.port !== "8180");
  }
}

/** No access, refresh or ID token may be readable by browser JavaScript (E12 AC1). */
export async function expectNoTokenInBrowser(page: Page): Promise<void> {
  const exposed = await page.evaluate(() => {
    const values = [document.cookie, document.documentElement.outerHTML];
    for (const store of [localStorage, sessionStorage]) {
      for (let i = 0; i < store.length; i++) values.push(store.getItem(store.key(i) ?? "") ?? "");
    }
    return values.some((v) => /eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\./.test(v));
  });
  expect(exposed).toBe(false);
}

/** Public ids of the seeded applications (scripts/local/initdb/03-demo-data.sql). URLs never carry sk_id_curr. */
export const DEMO = {
  officerCase: "f0155e69-6681-49e9-86c0-6c92e99d27c9", // 100002, HN01, manual review
  approved: "660d6fd8-0cb9-4aa2-b279-cfc342be4e9e", // 100533
  otherBranch: "425478cc-e1e9-4da2-a7f3-bf22ff734e3c", // 100561, HCM02
  underwriterOwn: "a1202dfb-1bf4-4942-9894-2523ea299667", // 100600, entered by the underwriter
  applicantARejected: "4619a4eb-f94f-4fb9-ad3f-c28bb366caf6", // 100417
  applicantBApproved: "88d3098b-e09e-42c6-a814-0259cc0185f7", // 100700
} as const;

export const ref = (id: string) => `HS-${id.replace(/-/g, "").slice(0, 8).toUpperCase()}`;

/** A synthetic 12-digit citizen ID that no seeded customer has. */
export function randomCitizenId(): string {
  return `0990${String(Math.floor(Math.random() * 1e8)).padStart(8, "0")}`;
}

/** A tiny valid PNG to upload as an ID card photo. */
export const PNG = {
  name: "cccd.png",
  mimeType: "image/png",
  buffer: Buffer.from(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
    "base64",
  ),
};
