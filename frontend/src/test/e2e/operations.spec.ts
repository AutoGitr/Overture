import type { Page } from "@playwright/test";
import type { JobEvent } from "../../generated/rest/types.gen";
import {
  appSettings,
  assetIssue,
  renamerEvent,
  assetsArtEvent,
  logEntry,
  syncEvent,
  auditEvent,
  auditResult,
  itemDownload,
} from "../helpers/fixtures";
import { epoch, expect, logIn, realtimeSnapshot, test, expectNoOverflow } from "./fixtures";

test.use({ settings: appSettings({ art_download_workers: 2 }) });

test("assets keeps every part of its results in place while downloads come and go", async ({
  page,
  realtime,
}) => {
  await logIn(page);
  let sequence = 0;
  const emit = (event: string, data: unknown) =>
    realtime.emit({ epoch, sequence: ++sequence, event, data });
  const emitRun = (status: "progress" | "completed", settled: number, log?: string) =>
    emit(
      "job",
      assetsArtEvent(status, {
        total: 3,
        done: 3,
        settled,
        log_targets: { Queued: 3, Downloaded: settled },
        log_outcomes: { Downloaded: settled + 1 },
        log: log ? logEntry("Downloaded", log, "written") : null,
      }),
    );
  const emitDownload = (id: string, title: string, status: "started" | "completed") =>
    emit(
      "download",
      itemDownload(id, 1, status, { target: { ...itemDownload(id, 1, status).target, title } }),
    );

  emitRun("progress", 0, "Queued");
  emitDownload("first", "Alien", "started");
  emitDownload("second", "Brazil", "started");
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  const art = dialog.getByRole("region", { name: "Art", exact: true });
  const log = art.getByRole("log");
  const downloads = art.getByRole("region", { name: "Downloads" });
  const rows = downloads.locator(".download-title");
  await expect(rows).toHaveText(["Alien", "Brazil"]);
  // The popup grows with its log and stays centred, so places are measured
  // from the panel's top, both read at once: a log line arriving between two
  // reads moves the panel.
  const places = async () =>
    art.evaluate((panel) => {
      const { top } = panel.getBoundingClientRect();
      const [, second] = panel.querySelectorAll(".download-title");
      return [second, panel.querySelector("[role=log]")].map(
        (part) => part!.getBoundingClientRect().top - top,
      );
    });
  const dialogBox = await dialog.locator(".popup-content").boundingBox();
  const before = await places();

  // A finished download leaves its row idle; the next one takes that row.
  emitDownload("first", "Alien", "completed");
  emitRun("progress", 1, "Alien");
  await expect(rows).toHaveText(["Idle", "Brazil"]);
  await expect(log).toContainText("Alien");
  expect(await places()).toEqual(before);

  emitDownload("third", "Casablanca", "started");
  await expect(rows).toHaveText(["Casablanca", "Brazil"]);
  expect(await places()).toEqual(before);
  await expect(art.getByTitle("Downloads waiting or still running")).toHaveText(/^queued\s*2$/);

  emitDownload("second", "Brazil", "completed");
  emitDownload("third", "Casablanca", "completed");
  emitRun("completed", 3, "Casablanca");
  await expect(downloads).toHaveCount(0);
  await expect(art.getByTitle("Downloads waiting or still running")).toHaveText(/^queued\s*0$/);
  await expect(dialog.getByRole("button", { name: "Clear results" })).toBeVisible();
  // Finished downloads give their rows back; the popup stays centred.
  const finalBox = await dialog.locator(".popup-content").boundingBox();
  expect(finalBox!.height).toBeLessThan(dialogBox!.height + 3 * 24);
  expect(finalBox!.y + finalBox!.height / 2).toBeCloseTo(dialogBox!.y + dialogBox!.height / 2, 0);
});

test("the operations popup stays centred, as tall as each tab needs", async ({
  page,
  realtime,
}) => {
  await logIn(page);
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  const content = dialog.locator(".popup-content");
  const body = dialog.locator(".popup-body");
  const viewport = page.viewportSize()!;
  const placement = async () => {
    const box = (await content.boundingBox())!;
    expect(box.y).toBeGreaterThan(0);
    expect(box.y + box.height).toBeLessThan(viewport.height);
    expect(box.y + box.height / 2).toBeCloseTo(viewport.height / 2, 0);
    return [box.x, box.width];
  };
  const columns = await placement();
  for (const tab of ["Sync", "Renamer", "Audit", "Assets"]) {
    await dialog.getByRole("tab", { name: tab }).click();
    expect(await placement()).toEqual(columns);
    await expectNoOverflow(body);
  }
  realtime.emit({
    epoch,
    sequence: 1,
    event: "job",
    data: syncEvent("started"),
  });
  await dialog.getByRole("tab", { name: "Sync" }).click();
  await expect(dialog.getByRole("log")).toBeVisible();
  // A log asks only for its lines, so an empty one leaves the popup short.
  expect(await placement()).toEqual(columns);
  expect(await body.evaluate((el) => el.scrollHeight - el.clientHeight)).toBe(0);
  expect((await dialog.getByRole("log").boundingBox())!.height).toBeLessThan(3 * 24);
});

test("restart restores stopped results and an active download leaves sync free", async ({
  page,
  realtime,
}) => {
  const snapshot = {
    ...realtimeSnapshot,
    jobs: [assetsArtEvent("stopped", { done: 1, total: 3 })],
  };
  realtime.setSnapshot(snapshot);
  await page.route("**/api/realtime/snapshot", async (route) => route.fulfill({ json: snapshot }));
  await logIn(page);
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  await expect(dialog.getByRole("tab", { name: /Assets/ }).locator(".tab-badge")).toHaveCount(0);
  await expect(dialog.getByText("Stopped", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0);

  realtime.emit({
    epoch,
    sequence: 1,
    event: "download",
    data: itemDownload("new-download", 1, "started"),
  });
  // Downloads run beside every operation, so none waits for them.
  await dialog.getByRole("tab", { name: /Sync/ }).click();
  await expect(dialog.getByText(/Wait for/)).toHaveCount(0);
});

async function openSidebarAssets(page: Page) {
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  await dialog.getByRole("checkbox", { name: "Current sidebar items 1 movie" }).check();
  await dialog
    .getByRole("region", { name: "Art", exact: true })
    .getByRole("checkbox", { name: "Enabled" })
    .uncheck();
  return dialog;
}

test("a refused assets run never flashes the operations popup", async ({ page }) => {
  await page.route("**/api/assets", async (route) =>
    route.fulfill({ status: 409, json: { detail: "Wait for full sync to finish" } }),
  );
  await logIn(page);
  const dialog = await openSidebarAssets(page);

  // Sample the popup on every frame from the click until the refusal shows.
  await page.evaluate(() => {
    const frames: string[] = [];
    (window as unknown as { frames_: string[] }).frames_ = frames;
    const sample = () => {
      const content = document.querySelector(".popup-content");
      const footer = document.querySelector(".popup-footer")?.textContent ?? "";
      if (content) frames.push(`${Math.round(content.getBoundingClientRect().height)}|${footer}`);
      if (!document.querySelector("[role=alert]")) requestAnimationFrame(sample);
    };
    requestAnimationFrame(sample);
  });
  await dialog.getByRole("button", { name: "Run now" }).click();
  await expect(page.getByRole("alert")).toContainText("Wait for full sync to finish");
  const frames = await page.evaluate(() => (window as unknown as { frames_: string[] }).frames_);

  expect(frames.length).toBeGreaterThan(0);
  expect(new Set(frames).size).toBe(1);
  await expect(dialog.getByRole("button", { name: "Run now" })).toBeEnabled();
});

/** Open the operations popup on *tab*, showing the finished run *job* restores. */
async function openFinishedRun(
  page: Page,
  realtime: { setSnapshot: (snapshot: unknown) => void },
  tab: string,
  job: JobEvent,
  findings: unknown[],
) {
  const snapshot = { ...realtimeSnapshot, jobs: [job] };
  realtime.setSnapshot(snapshot);
  await page.route("**/api/realtime/snapshot", async (route) => route.fulfill({ json: snapshot }));
  await page.route("**/api/job-snapshots/results/*", async (route) =>
    route.fulfill({ json: { items: findings, run_id: "run" } }),
  );
  await logIn(page);
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  await dialog.getByRole("tab", { name: tab }).click();
  return dialog;
}

test("long findings and a long log share the popup without making it scroll", async ({
  page,
  realtime,
}) => {
  const lines = 2000;
  await page.route("**/api/job-snapshots/log/*", async (route) => {
    const query = new URL(route.request().url()).searchParams;
    const offset = Number(query.get("offset"));
    const limit = Math.min(Number(query.get("limit")), lines - offset);
    const items = Array.from({ length: limit }, (_, index) =>
      logEntry("Matched", `Title ${offset + index}`, "The server shows this image"),
    );
    return route.fulfill({ json: { items, offset, run_id: "run", total: lines } });
  });
  const findings = Array.from({ length: 30 }, (_, index) =>
    auditResult({ item_id: index + 1, title: `Title ${index}`, hamming: 16 }),
  );
  const dialog = await openFinishedRun(
    page,
    realtime,
    "Audit",
    auditEvent("completed", {
      done: lines,
      total: lines,
      results_total: findings.length,
      log_targets: { Matched: lines },
      log_outcomes: { Matched: lines },
    }),
    findings,
  );
  await expect(dialog.getByText("30 results", { exact: true })).toBeVisible();
  await expect(dialog.getByRole("log").getByText("Title 1999")).toBeVisible();
  const body = dialog.locator(".popup-body");
  expect(await body.evaluate((el) => el.scrollHeight - el.clientHeight)).toBe(0);
});

test("an audit finding opens what it is about, and does not tick its row", async ({
  page,
  realtime,
}) => {
  const dialog = await openFinishedRun(
    page,
    realtime,
    "Audit",
    auditEvent("completed", {
      done: 1,
      total: 1,
      results_total: 1,
    }),
    [auditResult({ item_id: 1, art_type: "background", hamming: 16 })],
  );
  const finding = dialog.getByRole("checkbox", { name: /^Alien/ });
  await expect(finding).toBeChecked();
  const link = dialog.getByRole("link", { name: "Alien" });
  const opened = page.context().waitForEvent("page");
  await link.click({ modifiers: ["ControlOrMeta"] });
  await (await opened).close();
  await expect(finding).toBeChecked();
  await link.click();
  await expect(page).toHaveURL(/\/movies\/1-alien\/art\/background$/);
  await expect(dialog).toBeHidden();
});

test("a finding's outcome stays inside its row", async ({ page, realtime }) => {
  const dialog = await openFinishedRun(
    page,
    realtime,
    "Renamer",
    renamerEvent("completed", {
      done: 1,
      total: 1,
      results_total: 1,
    }),
    [assetIssue({ deleted: true, potential_false_positive: true })],
  );
  const outcome = dialog.getByTitle("Deleted", { exact: true });
  await expect(outcome).toBeVisible();
  const row = (await dialog.locator(".issue").boundingBox())!;
  const word = (await outcome.boundingBox())!;
  expect(word.x + word.width).toBeLessThanOrEqual(row.x + row.width);
  const list = dialog.locator(".virtual-list-wrapper").first();
  await expectNoOverflow(list);
});

test("a source moves with the pointer that drags its handle, a mouse or a finger", async ({
  page,
  isMobile,
}) => {
  await logIn(page);
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const rows = page.getByRole("region", { name: "Themes", exact: true }).getByRole("listitem");
  const last = rows.nth(-1);
  await last.scrollIntoViewIfNeeded();
  const [name, first] = await Promise.all([last.textContent(), rows.first().textContent()]);
  const centre = async (locator: typeof last) => {
    const box = (await locator.boundingBox())!;
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  };
  const from = await centre(last.getByRole("button"));
  const to = { x: from.x, y: (await centre(rows.first())).y };

  if (isMobile) {
    const touch = await page.context().newCDPSession(page);
    const send = async (
      type: "touchStart" | "touchMove" | "touchEnd",
      touchPoints: (typeof to)[],
    ) => touch.send("Input.dispatchTouchEvent", { type, touchPoints });
    await send("touchStart", [from]);
    await send("touchMove", [{ x: from.x, y: from.y - 12 }]);
    await send("touchMove", [to]);
    await send("touchEnd", []);
  } else {
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move(to.x, to.y, { steps: 5 });
    await page.mouse.up();
  }

  await expect(rows.first()).toHaveText(name!);
  await expect(rows.nth(1)).toHaveText(first!);
});
