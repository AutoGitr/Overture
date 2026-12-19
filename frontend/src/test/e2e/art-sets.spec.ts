import { artCandidate } from "../helpers/fixtures";
import { expect, logIn, test } from "./fixtures";

const SETS = "**/api/library/items/2/art-sets";

function piece(slot: string, shape: "poster" | "background", number: number) {
  const [width, height] = shape === "poster" ? [1000, 1500] : [1920, 1080];
  return {
    target: slot,
    art_type: shape,
    item_id: 2,
    season_id: number,
    selected: number === 1,
    art: artCandidate({
      source: "mediux",
      creator: "maker",
      url: `https://img.mediux.io/${shape}/${number}.jpg`,
      preview_url: null,
      width,
      height,
    }),
  };
}

test("a Set's images fit the screen and are applied at once", async ({ page }) => {
  const sets = [5, 6].map((id) => ({
    kind: "show",
    set_id: id,
    title: `Twin Peaks (1990) Set ${id}`,
    creator: "maker",
    language: "en",
    downloads: 900,
  }));
  await page.route("https://img.mediux.io/**", async (route) =>
    route.fulfill({
      contentType: "image/svg+xml",
      body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 3"><rect width="2" height="3" fill="teal"/></svg>',
    }),
  );
  await page.route(SETS, async (route) => route.fulfill({ json: { sets } }));
  await page.route(`${SETS}/show/*`, async (route) =>
    route.fulfill({
      json:
        route.request().method() === "POST"
          ? { applied: 8, errors: [] }
          : {
              ...sets[0],
              pieces: [
                piece("Twin Peaks", "poster", 1),
                ...[2, 3, 4, 5, 6, 7, 8].map((n) => piece(`Twin Peaks S0${n}`, "poster", n)),
                piece("Twin Peaks", "background", 9),
              ],
            },
    }),
  );
  await logIn(page, "/shows/2-twin-peaks/art/poster");
  await page.getByRole("button", { name: "Browse Mediux Sets" }).click();

  const dialog = page.getByRole("dialog", { name: "Mediux Sets" });
  await expect(dialog.getByRole("img", { name: "Twin Peaks poster" })).toBeVisible();
  await expect(dialog.getByRole("list", { name: "Sets" })).toContainText("by maker");
  const body = dialog.locator(".popup-body");
  expect(
    await body.evaluate((element) => element.scrollWidth - element.clientWidth),
  ).toBeLessThanOrEqual(0);
  await dialog.getByRole("button", { name: "Apply Set" }).click();
  await expect(page.getByText("Applied 8 images from the Set.")).toBeVisible();
});
