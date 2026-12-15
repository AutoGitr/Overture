import type { Page } from "@playwright/test";
import {
  appSettings,
  assetIssue,
  renamerEvent,
  assetsArtEvent,
  collection,
  jobMetadata,
  logEntry,
  mediaSummary,
  mediaServers,
  auditEvent,
  auditResult,
} from "../helpers/fixtures";
import { epoch, expect, logIn, realtimeSnapshot, test } from "./fixtures";

test("assets keeps every part of its results in place while downloads come and go", async ({
  page,
  realtime,
}) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({ json: appSettings({ art_download_workers: 2 }) }),
  );
  await logIn(page);
  let sequence = 0;
  const emit = (event: string, data: unknown) =>
    realtime.emit({ epoch, sequence: ++sequence, event, data });
  const emitRun = (status: "progress" | "completed", settled: number, log?: string) =>
    emit(
      `assets.art.${status}`,
      assetsArtEvent({
        job: jobMetadata("assets_art", status),
        total: 3,
        done: 3,
        settled,
        run_id: "run",
        log_total: settled + 1,
        log_targets: { Queued: 3, Downloaded: settled },
        log: log ? logEntry("Downloaded", log, "written") : null,
      }),
    );
  const emitDownload = (id: string, title: string, status: "started" | "completed") =>
    emit(`download.${status}`, {
      job: {
        id,
        kind: "download",
        status,
        target: {
          target_type: "item",
          job_type: "art",
          media_item_id: 1,
          title,
          art_type: "poster",
        },
      },
    });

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
  // from the panel's top.
  const offset = async (box: { y: number } | null) => box!.y - (await art.boundingBox())!.y;
  const dialogBox = await dialog.locator(".popup-content").boundingBox();
  const logTop = await offset(await log.boundingBox());
  const brazil = await offset(await rows.nth(1).boundingBox());

  // A finished download leaves its row idle; the next one takes that row.
  emitDownload("first", "Alien", "completed");
  emitRun("progress", 1, "Alien");
  await expect(rows).toHaveText(["Idle", "Brazil"]);
  expect(await offset(await rows.nth(1).boundingBox())).toBe(brazil);
  expect(await offset(await log.boundingBox())).toBe(logTop);

  emitDownload("third", "Casablanca", "started");
  await expect(rows).toHaveText(["Casablanca", "Brazil"]);
  expect(await offset(await rows.nth(1).boundingBox())).toBe(brazil);
  expect(await offset(await log.boundingBox())).toBe(logTop);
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
    expect(await body.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
  }
  realtime.emit({
    epoch,
    sequence: 1,
    event: "sync.started",
    data: { job: { kind: "sync", status: "started" }, run_id: "run", log_total: 0 },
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
    jobs: [
      {
        event: "assets.art.stopped",
        data: {
          job: {
            kind: "assets_art",
            status: "stopped",
            error: {
              message: "Interrupted by application restart or shutdown",
            },
          },
          done: 1,
          total: 3,
          started_at: "2026-01-01T00:00:00Z",
          finished_at: "2026-01-01T00:01:00Z",
        },
      },
    ],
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
    event: "download.started",
    data: {
      job: {
        id: "new-download",
        kind: "download",
        status: "started",
        target: {
          target_type: "item",
          job_type: "art",
          media_item_id: 1,
          title: "Alien",
          art_type: "poster",
        },
      },
    },
  });
  // Downloads run beside every operation, so none waits for them.
  await dialog.getByRole("tab", { name: /Sync/ }).click();
  await expect(dialog.getByText(/Wait for/)).toHaveCount(0);
});

test("assets runs only the current sidebar search results", async ({ page }) => {
  await page.route("**/api/library/items?*", async (route) => {
    const movies = new URL(route.request().url()).searchParams.get("media_type") === "movie";
    await route.fulfill({
      json: {
        items: movies
          ? [
              mediaSummary({
                id: 1,
                title: "Alien",
                directors: ["Ridley Scott"],
                monitored: false,
              }),
              mediaSummary({
                id: 3,
                title: "Aliens",
                directors: ["James Cameron"],
                monitored: true,
              }),
            ]
          : [],
        total: movies ? 2 : 0,
      },
    });
  });
  let requestBody: unknown;
  await page.route("**/api/assets", async (route) => {
    requestBody = route.request().postDataJSON();
    await route.fulfill({ json: { art: "not_requested", themes: "started" } });
  });
  await logIn(page);
  await page.getByRole("button", { name: "Choose search field" }).click();
  await page.getByRole("menuitemradio", { name: "Director", exact: true }).click();
  await page.getByLabel("Search sidebar").fill("Ridley");
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  await dialog.getByRole("checkbox", { name: "Current sidebar items 1 movie" }).check();
  await dialog
    .getByRole("region", { name: "Art", exact: true })
    .getByRole("checkbox", { name: "Enabled" })
    .uncheck();
  await expect(dialog.getByRole("button", { name: "Save schedule" })).toBeDisabled();
  await dialog.getByRole("button", { name: "Run now" }).click();
  await expect.poll(() => requestBody).toMatchObject({ library_ids: [], item_ids: [1], art: null });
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

test("assets waits for a running full sync and says why", async ({ page, realtime }) => {
  await logIn(page);
  realtime.emit({
    epoch,
    sequence: 1,
    event: "sync.started",
    data: { job: { kind: "sync", status: "running" }, total: 10 },
  });
  const dialog = await openSidebarAssets(page);
  await expect(dialog.getByRole("button", { name: "Run now" })).toBeDisabled();
  await expect(dialog.getByText("Wait for the full sync to finish.")).toBeVisible();

  realtime.emit({
    epoch,
    sequence: 2,
    event: "sync.completed",
    data: { job: { kind: "sync", status: "completed" }, total: 10, done: 10 },
  });
  await expect(dialog.getByRole("button", { name: "Run now" })).toBeEnabled();
  await expect(dialog.getByText("Wait for the full sync to finish.")).toHaveCount(0);
});

test("Assets uses filtered collection rows as numeric theme targets on Jellyfin", async ({
  page,
}) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("jellyfin"), collections_supported: true }),
    }),
  );
  await page.route("**/api/collections{,?*}", async (route) =>
    route.fulfill({
      json: [collection({ id: 12, title: "Star Wars" }), collection({ id: 34, title: "Matrix" })],
    }),
  );
  let requestBody: unknown;
  await page.route("**/api/assets", async (route) => {
    requestBody = route.request().postDataJSON();
    await route.fulfill({ json: { art: "not_requested", themes: "started" } });
  });
  await logIn(page);
  // Every collection is in a group; the second click lists them all at once.
  await page.getByRole("button", { name: /^(Collections|Groups) \(/ }).click();
  await page.getByRole("button", { name: /^Groups \(.*show collections$/ }).click();
  await page.getByLabel("Search sidebar").fill("Star Wars");
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Operations", exact: true });
  await dialog.getByRole("checkbox", { name: "Current sidebar items 1 collection" }).check();
  await dialog
    .getByRole("region", { name: "Art", exact: true })
    .getByRole("checkbox", { name: "Enabled" })
    .uncheck();
  await expect(dialog.getByRole("button", { name: "Save schedule" })).toBeDisabled();
  await dialog.getByRole("button", { name: "Run now" }).click();
  await expect
    .poll(() => requestBody)
    .toMatchObject({ library_ids: [], collection_ids: [12], art: null });
});

/** Open the operations popup on *tab*, showing the finished run *job* restores. */
async function openFinishedRun(
  page: Page,
  realtime: { setSnapshot: (snapshot: unknown) => void },
  tab: string,
  job: { event: string; data: unknown },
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
    {
      event: "audit.completed",
      data: auditEvent({
        job: jobMetadata("audit", "completed"),
        run_id: "run",
        done: lines,
        total: lines,
        results_total: findings.length,
        results_found: findings.length,
        log_total: lines,
        log_targets: { Matched: lines },
        log_outcomes: { Matched: lines },
        started_at: "2026-01-01T00:00:00Z",
        finished_at: "2026-01-01T00:01:00Z",
      }),
    },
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
    {
      event: "audit.completed",
      data: auditEvent({
        job: jobMetadata("audit", "completed"),
        run_id: "run",
        done: 1,
        total: 1,
        results_total: 1,
        results_found: 1,
        started_at: "2026-01-01T00:00:00Z",
        finished_at: "2026-01-01T00:01:00Z",
      }),
    },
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
    {
      event: "renamer.completed",
      data: renamerEvent({
        job: jobMetadata("renamer", "completed"),
        run_id: "run",
        done: 1,
        total: 1,
        results_total: 1,
        issues_found: 1,
        started_at: "2026-01-01T00:00:00Z",
        finished_at: "2026-01-01T00:01:00Z",
      }),
    },
    [assetIssue({ deleted: true, potential_false_positive: true })],
  );
  const outcome = dialog.getByTitle("Deleted", { exact: true });
  await expect(outcome).toBeVisible();
  const row = (await dialog.locator(".issue").boundingBox())!;
  const word = (await outcome.boundingBox())!;
  expect(word.x + word.width).toBeLessThanOrEqual(row.x + row.width);
  const list = dialog.locator(".virtual-list-wrapper").first();
  expect(await list.evaluate((el) => el.scrollWidth - el.clientWidth)).toBe(0);
});
