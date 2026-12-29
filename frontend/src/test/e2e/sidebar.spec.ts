import { assertRoute, expect, logIn, test, openSidebar, IMAGE } from "./fixtures";
import {
  appSettings,
  catalogDetail,
  catalogEntry,
  catalogRow,
  mediaItem,
  mediaSummary,
} from "../helpers/fixtures";

test.use({ settings: appSettings({ tmdb_configured: true, auto_match_art: false }) });

test("sidebar row hit areas preserve selection, poster links, and badge actions", async ({
  page,
  context,
}) => {
  const items = Array.from({ length: 100 }, (_, index) =>
    mediaSummary({
      id: index + 1,
      title: `Movie ${String(index).padStart(3, "0")}`,
      server_item_id: "1",
      server_poster_version: "v1",
    }),
  );
  await page.route("**/api/library/items?*", async (route) => route.fulfill({ json: { items } }));
  await page.route("**/api/library/items/100", async (route) =>
    route.fulfill({
      json: mediaItem({
        id: 100,
        title: "Movie 099",
        server_item_id: "1",
        server_poster_version: "v1",
      }),
    }),
  );
  await context.route("**/api/library/items/*/provider-**", async (route) => route.fulfill(IMAGE));
  await page.route("**/api/themes/search?**", async (route) =>
    route.fulfill({ json: { results: [] } }),
  );
  await logIn(page);
  const row = page.locator(".sidebar-item").filter({ hasText: "Movie 099" });
  await page.locator(".sidebar .virtual-list-wrapper").evaluate((element) => {
    element.scrollTop = element.scrollHeight;
  });
  await expect(row).toBeVisible();
  await page.getByLabel("Search sidebar").fill("Movie 099");
  await expect(row).toBeVisible();

  const poster = page.getByRole("link", { name: "Open poster for Movie 099 in new tab" });
  const popupPromise = page.waitForEvent("popup");
  await poster.click();
  const popup = await popupPromise;
  await popup.close();
  await assertRoute(page, "/movies");

  // Click padding, outside the title button's own box, using browser hit testing.
  await row.click({ position: { x: 3, y: 3 } });
  await assertRoute(page, "/movies/100-movie-099");
  await openSidebar(page);
  await page.getByRole("button", { name: "Open art for Movie 099" }).click();
  await assertRoute(page, "/movies/100-movie-099/art/poster");
  await openSidebar(page);
  await page.getByRole("button", { name: "Open themes for Movie 099" }).click();
  await assertRoute(page, "/movies/100-movie-099/themes");
  await openSidebar(page);
  await page.getByRole("button", { name: "Select Movie 099", exact: true }).focus();
  await page.keyboard.press("Enter");
  await assertRoute(page, "/movies/100-movie-099");
});

test("catalog browsing filters drafts and saves and discards artwork on desktop and mobile", async ({
  page,
}) => {
  let detail = catalogDetail({
    entry: catalogEntry({ poster_url: "https://image.tmdb.org/t/p/original/catalog.jpg" }),
    library_item_id: 1,
  });
  await page.route("https://image.tmdb.org/**", async (route) => route.fulfill(IMAGE));
  await page.route("**/api/catalog/catalog?*", async (route) => {
    const type = new URL(route.request().url()).searchParams.get("media_type");
    return route.fulfill({
      json:
        type === "movie"
          ? [
              catalogRow({ ...(detail.draft ?? detail.entry), has_draft: !!detail.draft }),
              catalogRow({ entry_key: "tmdb-329865", title: "Arrival", tmdb_id: 329_865 }),
            ]
          : [],
    });
  });
  await page.route("**/api/catalog/catalog/movie/tmdb-348", async (route) =>
    route.fulfill({ json: detail }),
  );
  await page.route("**/api/catalog/catalog/movie/tmdb-348/draft", async (route) => {
    detail = {
      ...detail,
      draft:
        route.request().method() === "DELETE"
          ? null
          : { ...(detail.draft ?? detail.entry), ...route.request().postDataJSON() },
    };
    return route.fulfill({ json: detail });
  });
  await page.route("**/api/tmdb/movie/348/art/poster/sources*", async (route) =>
    route.fulfill({
      json: {
        sources: {
          tmdb: [
            {
              url: "https://image.tmdb.org/t/p/original/poster.jpg",
              art_type: "poster",
              source: "tmdb",
              width: 1000,
              height: 1500,
            },
          ],
        },
      },
    }),
  );
  await logIn(page);
  const browse = page.getByRole("switch", { name: "Browse OvertureDB" });
  // The switch follows the route, which changes once navigation settles.
  await browse.click();
  await expect(browse).toBeChecked();
  await assertRoute(page, "/overturedb/movies");
  await expect(page.getByRole("button", { name: "Select Arrival", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Select Alien", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Alien", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "TMDB", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "OVERTUREDB", exact: true })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: /^(CATALOG|DRAFT)$/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open in library", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Use artwork 1000x1500 from TMDB" }).click();
  await expect(page.getByRole("button", { name: "Discard draft" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "OVERTUREDB", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Clear poster", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Clear artwork", exact: true })).toHaveCount(0);
  await openSidebar(page);
  await expect(
    page.getByRole("link", { name: "Open poster for Alien in new tab" }),
  ).toHaveAttribute("href", "https://image.tmdb.org/t/p/original/poster.jpg");
  await page.getByRole("button", { name: "Open filters" }).click();
  await expect(page.getByText("Monitor status", { exact: true })).toHaveCount(0);
  await page
    .getByRole("radiogroup", { name: "Has draft" })
    .getByText("Present", { exact: true })
    .click();
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page.getByRole("button", { name: "Select Alien", exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Select Arrival", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Select Alien", exact: true }).click();
  await page.getByRole("button", { name: "Discard draft" }).click();
  await expect(page.getByRole("button", { name: "Discard draft" })).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "OVERTUREDB", exact: true })).toHaveCount(0);
  await openSidebar(page);
  await expect(page.getByText("No catalog entries found", { exact: true })).toBeVisible();
  await browse.click();
  await expect(browse).not.toBeChecked();
  await assertRoute(page, "/movies");
  await expect(page.getByRole("button", { name: "Select Alien", exact: true })).toBeVisible();
});
