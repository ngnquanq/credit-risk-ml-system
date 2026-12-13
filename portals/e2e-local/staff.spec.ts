/**
 * Staff portal journeys on the local stack (E11, E12, E13, ADR-0013, ADR-0014). One describe per
 * role, run in order: the auditor checks what the others did.
 */
import { expect, test } from "@playwright/test";
import { DEMO, PNG, expectNoTokenInBrowser, randomCitizenId, ref, signInAt } from "./helpers";

test.describe.configure({ mode: "serial" });

test.describe("loan officer (HN01)", () => {
  test("case view: masked customer, customer-facing reasons, no score, no decide buttons", async ({ page }) => {
    await signInAt(page, `/cases/${DEMO.officerCase}`, "officer.hn01");
    await expect(page.getByRole("heading", { name: `Application ${ref(DEMO.officerCase)}` })).toBeVisible();
    await expect(page.getByText("Lý Văn Đức")).toBeVisible();
    await expect(page.getByTestId("citizen-id")).toHaveText("••• ••• ••• 002");
    await expect(page.getByText("001091000002")).toHaveCount(0);
    await expect(page.getByText("40,000,000 ₫")).toBeVisible();
    await expect(page.getByText("External credit scores are low")).toBeVisible();
    await expect(page.getByText(/P\(default\)/)).toHaveCount(0);
    await expect(page.getByRole("button", { name: /approve|reject|record decision/i })).toHaveCount(0);
    await expectNoTokenInBrowser(page);
  });

  test("shows the full citizen ID only after giving a reason", async ({ page }) => {
    await signInAt(page, `/cases/${DEMO.officerCase}`, "officer.hn01");
    await page.getByRole("button", { name: "Show citizen ID and phone" }).click();
    await page.getByLabel("Why do you need the full numbers?").fill("E2E: customer at the counter, checking the card.");
    await page.getByRole("button", { name: "Show", exact: true }).click();
    await expect(page.getByTestId("citizen-id")).toHaveText("001091000002");
    await page.reload();
    await expect(page.getByTestId("citizen-id")).toHaveText("••• ••• ••• 002");
  });

  test("another branch's application is refused", async ({ page }) => {
    await signInAt(page, `/cases/${DEMO.otherBranch}`, "officer.hn01");
    await expect(page).toHaveURL(/\/forbidden$/);
    await expect(page.getByRole("heading", { name: "Not permitted" })).toBeVisible();
  });

  test("old numeric ids no longer open anything", async ({ page }) => {
    await signInAt(page, "/cases/100002", "officer.hn01");
    await expect(page.getByText(/could not be found|404/i).first()).toBeVisible();
  });

  test("can attach a verification note", async ({ page }) => {
    await signInAt(page, `/cases/${DEMO.officerCase}`, "officer.hn01");
    await page.getByLabel("Facts you verified in person").fill("E2E: employment contract checked at the branch.");
    await page.getByRole("button", { name: "Attach to case" }).click();
    await expect(page).toHaveURL(new RegExp(`/cases/${DEMO.officerCase}$`));
  });

  test("enters a walk-in application with the ID card and lands on the new case", async ({ page }) => {
    await signInAt(page, "/applications/new", "officer.hn01");
    await page.getByLabel("Full name (as on the ID card)").fill("Khách Thử Nghiệm");
    await page.getByLabel("Citizen ID (CCCD)").fill(randomCitizenId());
    await page.getByLabel("Mobile phone").fill("0900333444");
    await page.getByLabel("Date of birth").fill("1988-02-02");
    await page.getByTestId("upload-2").setInputFiles(PNG);
    await expect(page.getByText("Đã tải lên · cccd.png")).toBeVisible();
    const income = page.getByLabel("Annual income");
    await income.pressSequentially("240000000");
    await expect(income).toHaveValue("240,000,000");
    await page.getByLabel("Credit amount").pressSequentially("35000000");
    await page.getByLabel(/consented to the credit bureau check/).check();
    await page.getByRole("button", { name: "Submit application" }).click();
    await expect(page).toHaveURL(/\/cases\/[0-9a-f-]{36}$/);
    await expect(page.getByTestId("citizen-id")).toHaveText(/^••• ••• ••• \d{3}$/);
    await expect(page.getByText("35,000,000 ₫")).toBeVisible();
    await expect(page.getByText("ID card, front")).toBeVisible();
  });

  test("cannot open the review queue", async ({ page }) => {
    await signInAt(page, "/reviews", "officer.hn01");
    await expect(page).toHaveURL(/\/forbidden$/);
  });
});

test.describe("underwriter", () => {
  test("queue lists manual reviews oldest first and flags own submissions", async ({ page }) => {
    await signInAt(page, "/reviews", "underwriter");
    await expect(page.getByRole("cell", { name: ref(DEMO.officerCase) })).toBeVisible();
    await expect(page.getByRole("cell", { name: ref(DEMO.otherBranch) })).toBeVisible();
    const own = page.getByRole("row").filter({ hasText: ref(DEMO.underwriterOwn) });
    await expect(own.getByText("You submitted this one")).toBeVisible();
    await expect(own.getByRole("link", { name: "Open" })).toHaveCount(0);
  });

  test("reviews evidence, then the model explanation, then records a decision", async ({ page }) => {
    await signInAt(page, `/reviews/${DEMO.officerCase}`, "underwriter");
    await expect(page.getByRole("heading", { name: "1 · Evidence" })).toBeVisible();
    await expect(page.getByTestId("citizen-id")).toHaveText("••• ••• ••• 002");
    await expect(page.getByLabel("P(default) 0.31")).toBeVisible();
    await expect(page.getByRole("complementary", { name: "Review queue" })).toBeVisible();
    await expect(page.getByRole("img", { name: "Model contributions per input" })).toBeVisible();

    await page.getByLabel("Approve").check();
    await page.getByLabel("Reason (required)").fill("Payslips confirm the stated income.");
    await page.getByRole("button", { name: "Record decision" }).click();
    await expect(page).toHaveURL(/\/reviews$/);
    await expect(page.getByRole("cell", { name: ref(DEMO.officerCase) })).toHaveCount(0);
  });

  test("separation of duties: an own submission opens read-only", async ({ page }) => {
    await signInAt(page, "/reviews", "underwriter");
    const own = page.getByRole("row").filter({ hasText: ref(DEMO.underwriterOwn) });
    await own.getByRole("link", { name: "View read-only" }).click();
    await expect(page).toHaveURL(new RegExp(`/reviews/${DEMO.underwriterOwn}$`));
    await expect(page.getByText("Read-only review")).toBeVisible();
    await expect(page.getByRole("button", { name: "Record decision" })).toHaveCount(0);
    await page.getByRole("link", { name: "Back to queue" }).click();
    await expect(page).toHaveURL(/\/reviews$/);
  });
});

test.describe("risk managers (four eyes)", () => {
  test("a proposal needs a second risk manager", async ({ browser }) => {
    const first = await browser.newPage();
    await signInAt(first, "/policy", "risk.manager1");
    await first.getByLabel("Approve below").fill("0.22");
    await first.getByLabel("Reject above").fill("0.33");
    await first.getByLabel(/Rationale/).fill("E2E: cost matrix update for the next quarter.");
    await first.getByRole("button", { name: "Propose" }).click();
    await expect(first.getByText("Needs another risk manager")).toBeVisible();
    await first.close();

    const second = await browser.newPage();
    await signInAt(second, "/policy", "risk.manager2");
    await second.getByRole("button", { name: "Approve" }).first().click();
    await expect(second.getByText(/Approve below 0\.22, reject above 0\.33/)).toBeVisible();
    await second.close();
  });
});

test.describe("auditor", () => {
  test("reconstructs a decision: the override, the note and the audited reveal, never the numbers", async ({ page }) => {
    await signInAt(page, `/audit?id=${DEMO.officerCase}`, "auditor");
    const timeline = page.getByRole("table");
    await expect(timeline.getByText("review_decision").first()).toBeVisible();
    await expect(timeline.getByText("add_case_note").first()).toBeVisible();
    await expect(timeline.getByText("reveal_identity").first()).toBeVisible();
    await expect(page.getByText("001091000002")).toHaveCount(0);

    await page.goto(`/audit?id=${DEMO.otherBranch}`);
    await expect(page.getByRole("row").filter({ hasText: "denied" }).first()).toBeVisible();
  });

  test("cannot open a case, so cannot reveal anything", async ({ page }) => {
    await signInAt(page, `/cases/${DEMO.officerCase}`, "auditor");
    await expect(page).toHaveURL(/\/forbidden$/);
  });

  test("cannot open the review queue", async ({ page }) => {
    await signInAt(page, "/reviews", "auditor");
    await expect(page).toHaveURL(/\/forbidden$/);
  });
});

test("responses carry a strict CSP that only adds the document store", async ({ request }) => {
  const csp = (await request.get("/forbidden")).headers()["content-security-policy"];
  expect(csp).toContain("frame-ancestors 'none'");
  expect(csp).toContain("connect-src 'self' http://localhost:9000;");
});
