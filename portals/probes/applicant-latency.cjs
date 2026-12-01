// Synthetic browser probe for the isolated lab. Uses the normal portal and presigned upload.
const { chromium } = require("@playwright/test");
const { randomInt } = require("node:crypto");
const { setTimeout: delay } = require("node:timers/promises");

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aVxoAAAAASUVORK5CYII=", "base64");
const disposition = /Hồ sơ đã được duyệt|Hồ sơ chưa được duyệt|Hồ sơ cần thẩm định thêm/;
let stage = "configuration";

async function run() {
  const origin = new URL(process.env.LAB_PORTAL_URL || "https://apply.credit.local");
  if (!["https://apply.credit.local", "http://localhost:3001"].includes(origin.origin) ||
      process.env.CONFIRM_LAB_SYNTHETIC !== "1") throw new Error("Synthetic lab confirmation and a lab origin are required");
  const username = process.env.LAB_PROBE_USERNAME;
  const password = process.env.LAB_PROBE_PASSWORD;
  if (!username || !password) throw new Error("Set the lab synthetic account credentials");
  const resolver = process.env.LAB_BROWSER_HOST_RESOLVER;
  const browser = await chromium.launch({ channel: "chrome", args: resolver ? [`--host-resolver-rules=${resolver}`] : [] });
  let seconds;
  let observed = false;
  let submitted = false;
  let failure;
  try {
    const page = await browser.newPage({ ignoreHTTPSErrors: process.env.LAB_TRUST_TEST_CERT === "1" });
    page.on("requestfailed", request => {
      if (stage.startsWith("upload") && ["POST", "OPTIONS"].includes(request.method())) {
        console.error(JSON.stringify({ event: "portal_probe_upload_request_failed", stage,
          origin: new URL(request.url()).origin, error: request.failure()?.errorText }));
      }
    });
    stage = "login";
    await page.goto(new URL("/apply", origin).href);
    if (new URL(page.url()).origin !== origin.origin) {
      await page.locator("#username").fill(username);
      await page.locator("#password").fill(password);
      await page.locator("#kc-login").click();
      await page.waitForURL(url => url.origin === origin.origin && url.pathname === "/apply");
    }
    stage = "fill application";
    await page.locator("#full_name").fill("Người Thử Nghiệm");
    await page.locator("#citizen_id").fill("099" + String(randomInt(0, 1e9)).padStart(9, "0"));
    await page.locator("#birth_date").fill("1990-05-20");
    await page.locator("#phone").fill("0900111222");
    await page.locator("#monthly_income").pressSequentially("15000000");
    for (const slot of [2, 15]) {
      stage = `upload slot ${slot}`;
      await page.getByTestId(`upload-${slot}`).setInputFiles({ name: `probe-${slot}.png`, mimeType: "image/png", buffer: png });
      await page.getByText(`Đã tải lên · probe-${slot}.png`).waitFor();
    }
    await page.locator('[name="bureau_consent"]').check();
    stage = "submit";
    const start = performance.now();
    await page.getByRole("button", { name: "Gửi hồ sơ" }).click();
    await page.waitForURL(/\/applications\/[0-9a-f-]{36}$/, { timeout: 30000 });
    submitted = true;
    stage = "observe disposition";
    while (performance.now() - start < 30000) {
      if (await page.getByRole("heading", { name: disposition }).isVisible()) {
        seconds = (performance.now() - start) / 1000;
        observed = true;
        break;
      }
      await delay(1000);
      await page.reload({ waitUntil: "domcontentloaded", timeout: 10000 });
    }
    console.log(JSON.stringify({ application_id: new URL(page.url()).pathname.split("/").at(-1), visible_seconds: seconds ?? null, within_15_seconds: observed && seconds <= 15 }));
  } catch (error) {
    failure = { stage, name: error.name };
  } finally {
    await browser.close();
  }
  if (process.env.LAB_PROBE_PUSHGATEWAY) {
    stage = "publish metrics";
    const url = new URL("/metrics/job/credit_portal_probe", process.env.LAB_PROBE_PUSHGATEWAY);
    if (url.origin !== "http://127.0.0.1:19091") throw new Error("Use the lab Pushgateway port-forward on 127.0.0.1:19091");
    const metrics = [
      `crs_portal_probe_timestamp_seconds ${Math.floor(Date.now() / 1000)}`,
      `crs_portal_probe_submission_ok ${Number(submitted)}`,
      ...(submitted ? [`crs_portal_probe_within_15s ${Number(observed && seconds <= 15)}`] : []),
      ...(observed ? [`crs_portal_probe_visible_disposition_seconds ${seconds.toFixed(3)}`] : []),
    ];
    const response = await fetch(url, { method: "PUT", headers: { "content-type": "text/plain; version=0.0.4" }, body: metrics.join("\n") + "\n", signal: AbortSignal.timeout(5000) });
    if (!response.ok) throw new Error(`Pushgateway returned ${response.status}`);
  }
  if (failure) console.error(JSON.stringify({ event: "portal_probe_failed", stage: failure.stage, error: failure.name }));
  if (!observed || seconds > 15) process.exitCode = 1;
}
run().catch(error => {
  // Playwright errors sometimes contain filled field values or URLs with auth parameters.
  console.error(`Portal probe failed at ${stage} (${error.name})`);
  process.exitCode = 1;
});
