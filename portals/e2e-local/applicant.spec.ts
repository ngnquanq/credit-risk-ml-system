/** Applicant portal journeys on the local stack (E12, E14, E11 AC3, ADR-0014), on phone and desktop. */
import { expect, test } from "@playwright/test";
import { DEMO, PNG, completeSignIn, expectNoTokenInBrowser, randomCitizenId, ref, signInAt } from "./helpers";

test("estimator is public, groups thousands with commas and recomputes the instalment", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Ước tính khoản vay" })).toBeVisible();
  await expect(page.getByTestId("amount")).toHaveText("40,000,000 ₫");
  await page.getByLabel(/Số tiền cần vay/).fill("60000000");
  await expect(page.getByTestId("amount")).toHaveText("60,000,000 ₫");
  await expect(page.getByTestId("monthly")).toHaveText(/^\d{1,3}(,\d{3})+ ₫$/);
  await expect(page.getByRole("heading", { name: "3 bước" })).toBeVisible();
});

test("the header fits on one line and no page scrolls sideways, signed in or not", async ({ page }) => {
  const viewport = page.viewportSize()?.width ?? 0;
  await page.goto("/");
  for (const path of ["/", "/apply", `/applications/${DEMO.applicantARejected}`, "/applications"]) {
    await signInAt(page, path, "applicant.a@demo.local");
    const box = await page.locator(".site-header .container").boundingBox();
    expect(box?.height ?? 0, path).toBeLessThan(72);
    const width = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(width, path).toBeLessThanOrEqual(viewport);
  }
});

test("a declined applicant sees plain-language reasons, a timeline and no score", async ({ page }) => {
  await signInAt(page, `/applications/${DEMO.applicantARejected}`, "applicant.a@demo.local");
  await expect(page.getByRole("heading", { name: "Hồ sơ chưa được duyệt" })).toBeVisible();
  await expect(page.getByRole("heading", { name: `Hồ sơ ${ref(DEMO.applicantARejected)}` })).toBeVisible();
  await expect(page.getByText("Điểm tín dụng từ nguồn bên ngoài thấp")).toBeVisible();
  await expect(page.getByText("60,000,000 ₫")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Tiến trình" })).toBeVisible();
  await expect(page.getByText(/0\.52|score|P\(default\)/i)).toHaveCount(0);
  await page.getByText("Giải đáp về kết quả hồ sơ", { exact: true }).click();
  await expect(page.getByText(/cung cấp cho đơn vị đã tiếp nhận hồ sơ/)).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`/applications/${DEMO.applicantARejected}$`));
  await expectNoTokenInBrowser(page);
});

test("my applications lists only my own", async ({ page }) => {
  await signInAt(page, "/applications", "applicant.a@demo.local");
  await expect(page.getByRole("heading", { name: "Hồ sơ của tôi" })).toBeVisible();
  await expect(page.getByText(ref(DEMO.applicantARejected))).toBeVisible();
  await expect(page.getByText(ref(DEMO.applicantBApproved))).toHaveCount(0);
});

test("another applicant's application, an old numeric id or a guess all look missing", async ({ page }) => {
  for (const path of [`/applications/${DEMO.applicantBApproved}`, "/applications/100700"]) {
    await signInAt(page, path, "applicant.a@demo.local");
    await expect(page.getByText(/could not be found|404/i).first()).toBeVisible();
    await expect(page.getByText("Hồ sơ đã được duyệt")).toHaveCount(0);
  }
});

test("an applicant applies with ID photos; no amount, ID or phone ever appears in a URL", async ({ page }) => {
  const urls: string[] = [];
  page.on("request", (r) => urls.push(r.url()));
  const citizenId = randomCitizenId();

  await page.goto("/");
  await page.getByLabel(/Số tiền cần vay/).fill("30000000");
  await page.getByRole("button", { name: "Bắt đầu hồ sơ" }).click();
  await page.waitForURL((url) => url.port === "8180" || url.pathname === "/apply");
  await completeSignIn(page, "applicant.b@demo.local");
  await expect(page).toHaveURL(/\/apply$/);
  await expect(page.getByLabel("Bước 2 / 3")).toBeVisible();
  await expect(page.getByTestId("summary-amount")).toHaveText("30,000,000 ₫");

  await page.getByLabel("Họ và tên (theo CCCD)").fill("Người Thử Nghiệm");
  await page.getByLabel("Số CCCD").fill(citizenId);
  await page.getByLabel("Ngày sinh").fill("1990-05-20");
  await page.getByLabel("Số điện thoại").fill("0900 111 222");
  const income = page.getByLabel("Thu nhập hằng tháng");
  await income.pressSequentially("15000000");
  await expect(income).toHaveValue("15,000,000");

  await page.getByTestId("upload-2").setInputFiles(PNG);
  await expect(page.getByText("Đã tải lên · cccd.png").first()).toBeVisible();
  await page.getByTestId("upload-15").setInputFiles(PNG);
  await expect(page.getByText("Đã tải lên · cccd.png")).toHaveCount(2);

  await page.getByLabel(/Tôi đồng ý/).check();
  await page.getByRole("button", { name: "Gửi hồ sơ" }).click();
  await expect(page).toHaveURL(/\/applications\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("heading", { name: "Hồ sơ đang được đánh giá" })).toBeVisible();
  await expect(page.locator(".timeline").getByText("Đã nhận hồ sơ")).toBeVisible();

  const leaked = urls.filter((u) => /30000000|15000000|0900111222|amount=|term=/.test(u) || u.includes(citizenId));
  expect(leaked).toEqual([]);
});

test("submitting without the ID photos is stopped in the browser", async ({ page }) => {
  await signInAt(page, "/apply", "applicant.b@demo.local");
  await page.getByLabel("Họ và tên (theo CCCD)").fill("Người Thử Nghiệm");
  await page.getByLabel("Số CCCD").fill(randomCitizenId());
  await page.getByLabel("Ngày sinh").fill("1990-05-20");
  await page.getByLabel("Số điện thoại").fill("0900111222");
  await page.getByLabel("Thu nhập hằng tháng").pressSequentially("15000000");
  await page.getByLabel(/Tôi đồng ý/).check();
  await page.getByRole("button", { name: "Gửi hồ sơ" }).click();
  await expect(page).toHaveURL(/\/apply$/);
});
