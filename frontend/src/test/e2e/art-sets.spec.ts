import { artCandidate } from "../helpers/fixtures";
import { expect, logIn, test } from "./fixtures";

const SETS = "**/api/library/items/2/art-sets";

function piece(target: string, artType: "poster" | "season_poster" | "background", number: number) {
  const [width, height] = artType === "background" ? [1920, 1080] : [1000, 1500];
  return {
    target,
    slot: { art_type: artType, item_id: 2, season_id: number, collection_id: null, tmdb_id: null },
    selected: number === 1,
    in_library: true,
    art: artCandidate({
      source: "mediux",
      creator: "maker",
      url: `https://img.mediux.io/${artType}/${number}.jpg`,
      preview_url: null,
      width,
      height,
    }),
  };
}

test("every Set is shown in full, and applied without what is left out", async ({ page }) => {
  const sets = Array.from({ length: 24 }, (_, index) => index + 5).map((id) => ({
    kind: "show",
    set_id: id,
    title: `Twin Peaks (1990) Set ${id}`,
    creator: "maker",
    language: "en",
    downloads: 900,
  }));
  const read: string[] = [];
  let slots = 0;
  await page.route("https://img.mediux.io/**", async (route) =>
    route.fulfill({
      contentType: "image/svg+xml",
      body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 3"><rect width="2" height="3" fill="teal"/></svg>',
    }),
  );
  await page.route("**/api/library/items/2/art/poster/sources*", async (route) =>
    route.fulfill({ json: { sources: { mediux: [piece("Twin Peaks", "poster", 1).art] } } }),
  );
  await page.route(SETS, async (route) => route.fulfill({ json: { sets } }));
  await page.route(`${SETS}/show/*`, async (route) => {
    const request = route.request();
    if (request.method() === "POST") {
      slots = request.postDataJSON().slots.length;
      return route.fulfill({ json: { applied: slots, errors: [] } });
    }
    read.push(request.url());
    return route.fulfill({
      json: {
        ...sets[0],
        absent: 0,
        pieces: [
          piece("Twin Peaks", "poster", 1),
          ...[2, 3, 4, 5, 6, 7, 8].map((n) => piece(`Twin Peaks S0${n}`, "season_poster", n)),
          piece("Twin Peaks", "background", 9),
        ],
      },
    });
  });
  await logIn(page, "/shows/2-twin-peaks/art/poster");
  const first = page.getByRole("region", { name: "Twin Peaks (1990) Set 5" });
  await expect(first.getByRole("button", { name: "Twin Peaks background" })).toBeVisible();
  const shown = page.getByRole("region", { name: /Set \d/ });
  await expect(shown).toHaveCount(24);
  // Its images fill the rows of the Set, and the Set the panel.
  const [set, panel, background] = await Promise.all([
    first.boundingBox(),
    page.locator(".sets").boundingBox(),
    first.getByRole("button", { name: "Twin Peaks background" }).boundingBox(),
  ]);
  expect(set!.width).toBeCloseTo(panel!.width, 0);
  const margin = set!.x + set!.width - (background!.x + background!.width);
  expect(margin).toBeLessThan(16);
  // A Set far below is read only once scrolled to.
  expect(read.some((url) => url.endsWith("/28"))).toBe(false);
  const body = page.locator(".detail-scroll");
  expect(
    await body.evaluate((element) => element.scrollWidth - element.clientWidth),
  ).toBeLessThanOrEqual(0);

  await page.getByRole("checkbox", { name: "Backgrounds" }).uncheck();
  await first.getByRole("button", { name: "Twin Peaks S02 season poster" }).click();
  await first.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByText("Applied 6 images by maker.")).toBeVisible();
  expect(slots).toBe(6);

  await shown.last().scrollIntoViewIfNeeded();
  await expect.poll(() => read.some((url) => url.endsWith("/28"))).toBe(true);
});
