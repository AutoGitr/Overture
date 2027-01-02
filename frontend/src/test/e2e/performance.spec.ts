import type { Page } from "@playwright/test";
import { epoch, expect, logIn, test } from "./fixtures";
import { logEntry, mediaItem, mediaSummary, renamerEvent } from "../helpers/fixtures";

const TITLES = 10_000;
/** The longest the page may stop responding; a frame every 50 ms feels instant. */
const LOAD_BUDGET_MS = 500;
const INTERACTION_BUDGET_MS = 300;
/** How long the page may take to apply a burst of live updates in total. */
const BURST_BUDGET_MS = 3000;

declare global {
  // eslint-disable-next-line @typescript-eslint/consistent-type-definitions -- only an interface merges into Window
  interface Window {
    longestTask: number;
  }
}

async function watchLongTasks(page: Page) {
  await page.addInitScript(() => {
    window.longestTask = 0;
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        window.longestTask = Math.max(window.longestTask, entry.duration);
      }
    }).observe({ type: "longtask", buffered: true });
  });
}

const longestTask = async (page: Page) => page.evaluate(() => window.longestTask);
const resetLongestTask = async (page: Page) => page.evaluate(() => (window.longestTask = 0));
/** Long tasks are reported after they end, so let the last one arrive. */
const settle = async (page: Page) =>
  page.evaluate(
    async () =>
      new Promise((resolve) => {
        setTimeout(resolve, 250);
      }),
  );

const items = Array.from({ length: TITLES }, (_, index) =>
  mediaSummary({ id: index + 1, title: `Movie ${String(index).padStart(5, "0")}` }),
);

test.beforeEach(async ({ page }) => {
  await watchLongTasks(page);
  await page.route("**/api/library/items?*", async (route) => route.fulfill({ json: { items } }));
  await page.route("**/api/library/items/*/provider-**", async (route) =>
    route.fulfill({
      contentType: "image/svg+xml",
      body: "<svg xmlns='http://www.w3.org/2000/svg'/>",
    }),
  );
  await logIn(page);
  await expect(page.locator(".sidebar-item").first()).toBeVisible();
  await settle(page);
});

test("a large library loads without freezing the page", async ({ page }) => {
  // Only the rows in view are mounted.
  expect(await page.locator(".sidebar-item").count()).toBeLessThan(100);
  expect(await longestTask(page)).toBeLessThan(LOAD_BUDGET_MS);
});

test("searching a large library and opening the result stays responsive", async ({ page }) => {
  const found = mediaItem({ id: TITLES, title: "Movie 09999" });
  await page.route(`**/api/library/items/${TITLES}`, async (route) =>
    route.fulfill({ json: found }),
  );
  await resetLongestTask(page);
  await page.getByLabel("Search sidebar").pressSequentially("Movie 09999", { delay: 20 });
  await expect(page.locator(".sidebar-item")).toHaveCount(1);
  await page.locator(".sidebar-item").click();
  await expect(page.getByRole("heading", { name: found.title })).toBeVisible();
  await settle(page);
  expect(await longestTask(page)).toBeLessThan(INTERACTION_BUDGET_MS);
});

test("a burst of live updates keeps a large library responsive", async ({ page, realtime }) => {
  await resetLongestTask(page);
  const started = Date.now();
  // Enough titles to show an update whose cost grows with those before it.
  for (let sequence = 1; sequence <= 1000; sequence += 1) {
    realtime.emit({
      epoch,
      sequence,
      event: "library.item.upserted",
      data: { item: { ...items[sequence], monitored: false }, source: "match" },
    });
  }
  await settle(page);
  // The timer queues behind every update, so it resolves once all are applied.
  expect(Date.now() - started).toBeLessThan(BURST_BUDGET_MS);
  await settle(page);
  expect(await longestTask(page)).toBeLessThan(INTERACTION_BUDGET_MS);
});

test("choosing from a dropdown keeps a large library responsive", async ({ page }) => {
  await resetLongestTask(page);
  await page.getByRole("combobox", { name: "Choose sort order" }).click();
  await page.getByRole("option").nth(1).click();
  await page.getByRole("combobox", { name: "Choose search field" }).click();
  await page.getByRole("option").nth(1).click();
  await settle(page);
  expect(await longestTask(page)).toBeLessThan(INTERACTION_BUDGET_MS);
});

test("a fast run is shown as it happens, with every line of its log", async ({
  page,
  realtime,
}) => {
  const TARGETS = 5000;
  const run = (done: number) =>
    realtime.emit({
      epoch,
      sequence: done + 1,
      event: "job",
      data: renamerEvent("progress", {
        done,
        total: TARGETS,
        log: done ? logEntry("Checked", `Movie ${done}`, "no issues found") : null,
        log_outcomes: { Checked: done },
        log_targets: { Checked: done },
      }),
    });
  run(0);
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  await dialog.getByRole("tab", { name: "Renamer" }).click();
  await expect(dialog.getByRole("log")).toBeVisible();

  const started = Date.now();
  for (let done = 1; done <= TARGETS; done += 1) run(done);
  await expect(dialog.getByText(`Movie ${TARGETS}`, { exact: true })).toBeVisible();

  expect(Date.now() - started).toBeLessThan(BURST_BUDGET_MS);
});
