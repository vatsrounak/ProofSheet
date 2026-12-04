import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const PY = process.env.PROOFSHEET_PYTHON ?? path.join(REPO, ".venv/bin/python");
const ORIGINAL = path.join(REPO, "fixtures/pricing_rev1_original.xlsx");

const verdict = (p: Page, id: string) => p.getByTestId(`verdict-${id}`);

async function pickSample(page: Page, label: string) {
  await page.goto("/");
  await page.getByRole("button", { name: label, exact: true }).click();
  await expect(page.getByTestId("results")).toBeVisible({ timeout: 90_000 });
}

test("original sample fails both pricing policies at 101 seats", async ({ page }) => {
  await pickSample(page, "Original");
  await expect(verdict(page, "discount_cap")).toHaveText("Violation found");
  await expect(verdict(page, "margin_floor")).toHaveText("Violation found");
  await expect(page.getByTestId("check-discount_cap").getByTestId("deal-seats")).toHaveText("101");
  await expect(page.getByTestId("check-margin_floor").getByTestId("deal-seats")).toHaveText("101");
  await expect(page.getByRole("heading", { name: "Standalone division check" })).toBeVisible();
});

test("cap-only passes discount cap but fails margin floor", async ({ page }) => {
  await pickSample(page, "Cap-only");
  await expect(verdict(page, "discount_cap")).toHaveText("Verified for the stated inputs");
  await expect(verdict(page, "margin_floor")).toHaveText("Violation found");
  await expect(page.getByTestId("check-margin_floor").getByTestId("deal-seats")).toHaveText("101");
});

test("repaired passes both pricing policies", async ({ page }) => {
  await pickSample(page, "Repaired");
  await expect(verdict(page, "discount_cap")).toHaveText("Verified for the stated inputs");
  await expect(verdict(page, "margin_floor")).toHaveText("Verified for the stated inputs");
});

test("real file upload of the original workbook", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Upload workbook").setInputFiles(ORIGINAL);
  await expect(page.getByTestId("results")).toBeVisible({ timeout: 90_000 });
  await expect(page.getByTestId("results")).toContainText("pricing_rev1_original.xlsx");
  await expect(verdict(page, "discount_cap")).toHaveText("Violation found");
  await expect(verdict(page, "margin_floor")).toHaveText("Violation found");
});

test("witness download is a valid workbook with B4=101, B5/B6 TRUE", async ({ page }) => {
  await pickSample(page, "Original");
  const link = page.getByTestId("check-margin_floor").getByRole("link", { name: /margin_floor_witness\.xlsx/ });
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  const saved = path.join(mkdtempSync(path.join(tmpdir(), "ps-e2e-")), download.suggestedFilename());
  await download.saveAs(saved);
  const out = execFileSync(
    PY,
    [
      "-c",
      "import sys,openpyxl;ws=openpyxl.load_workbook(sys.argv[1])['Pricing'];print(ws['B4'].value,ws['B5'].value,ws['B6'].value)",
      saved,
    ],
    { encoding: "utf8" },
  ).trim();
  expect(out).toBe("101 True True");
});
