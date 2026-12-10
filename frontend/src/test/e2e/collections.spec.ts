import { chooseOption, expect, expectNotificationsAbove, logIn, test } from "./fixtures";
import {
  appSettings,
  collectionDetail,
  collectionRule,
  mediaSummary,
  mediaServers,
} from "../helpers/fixtures";

const first = mediaSummary({ id: 1, title: "First", library_id: "movies", server_item_id: "m1" });
const second = mediaSummary({ id: 2, title: "Second", library_id: "movies", server_item_id: "m2" });

test("a collection set previews and creates its collections without horizontal overflow", async ({
  page,
}) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/library/libraries{,?*}", async (route) =>
    route.fulfill({
      json: [{ id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 7 }],
    }),
  );
  await page.route("**/api/collections{,?*}", async (route) => route.fulfill({ json: [] }));
  await page.route("**/api/collections/sets/preview", async (route) =>
    route.fulfill({
      json: [
        {
          value: "1990",
          title: "1990s",
          member_count: 3,
          below_minimum: false,
          collection_id: null,
        },
        {
          value: "2000",
          title: "2000s",
          member_count: 1,
          below_minimum: true,
          collection_id: null,
        },
      ],
    }),
  );
  let saved: unknown = null;
  await page.route("**/api/collection-groups/*", async (route) => {
    if (route.request().method() === "PUT") saved = route.request().postDataJSON();
    return route.fulfill({ json: saved ?? {} });
  });
  await logIn(page, "/collections/new");
  await expect(page.getByRole("button", { name: "Setup", exact: true })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  await expect(page.getByRole("button", { name: "Settings", exact: true })).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await page.getByText("One per value", { exact: true }).click();
  await page
    .getByRole("region", { name: "Collection setup", exact: true })
    .getByLabel(/^Group/)
    .fill("Decades");
  await page.getByRole("button", { name: "Preview collections", exact: true }).click();
  await expect(page.getByText("1 collection, 1 below the minimum.")).toBeVisible();
  await expect(page.locator("body")).toHaveJSProperty(
    "scrollWidth",
    await page.locator("body").evaluate((element) => element.clientWidth),
  );
  await page
    .getByRole("group", { name: "Save", exact: true })
    .getByRole("button", { name: "Save", exact: true })
    .click();
  await expect
    .poll(() => saved)
    .toMatchObject({ generator: { dimension: "decade", library_ids: ["movies"] } });
  // A saved set opens as its group.
  await expect(page).toHaveURL(/\/collections\/groups\/Decades$/);
});

test("collection members, metadata and rule views work on desktop and mobile", async ({ page }) => {
  // Append keeps members chosen by hand next to what the criteria match.
  const rule = collectionRule({ sync_mode: "append" });
  let detail = collectionDetail({
    id: 12,
    title: "Saga",
    library_ids: ["movies"],
    child_count: 2,
    member_ids: [first.id, second.id],
    rule,
    effective_sync_mode: "append",
  });
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/library/libraries{,?*}", async (route) =>
    route.fulfill({
      json: [{ id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 2 }],
    }),
  );
  await page.route("**/api/library/items?*", async (route) =>
    route.fulfill({ json: { items: [first, second], total: 2 } }),
  );
  await page.route("**/api/collections{,?*}", async (route) => route.fulfill({ json: [detail] }));
  await page.route("**/api/collections/12{,?*}", async (route) => {
    if (route.request().method() === "PUT")
      detail = { ...detail, ...route.request().postDataJSON() };
    await route.fulfill({ json: detail });
  });
  await page.route("**/api/collection-groups{,?*}", async (route) =>
    route.fulfill({
      json: [
        { name: "default-decades", set: null },
        { name: "Weekend", set: null },
      ],
    }),
  );
  await page.route("**/api/collections/12/art/*/sources?*", async (route) =>
    route.fulfill({ json: { sources: {}, current_url: null } }),
  );
  await page.route("**/api/collections/12/members{,?*}", async (route) => {
    const body = route.request().postDataJSON();
    detail = {
      ...detail,
      member_ids: body.member_ids,
      child_count: body.member_ids.length,
      order_type: body.order_type,
    };
    await route.fulfill({ json: detail });
  });
  await logIn(page);
  await page.goto("/collections/12-saga");
  const title = page.getByLabel("Title", { exact: true });
  await title.fill("");
  // Save stays unavailable, and says why, until the form can be saved.
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  await expect(page.getByRole("status").filter({ hasText: "Enter a title" })).toBeVisible();
  await title.fill("Saga");
  await page.getByRole("link", { name: "Members", exact: true }).click();
  await page.getByRole("button", { name: "Move First down", exact: true }).click();
  await expect(page.getByRole("listitem").first()).toContainText("Second");
  await page.getByRole("button", { name: "Move First up", exact: true }).click();
  await expect(page.getByRole("listitem").first()).toContainText("First");
  await page
    .getByRole("button", { name: "Drag First to reorder" })
    .dragTo(page.getByRole("listitem").nth(1));
  await expect(page.getByRole("listitem").first()).toContainText("Second");
  await page.getByRole("button", { name: "Remove First from collection" }).click();
  await expect(page.getByRole("listitem")).toHaveCount(1);
  const views = page.getByRole("navigation", { name: "Configure sections" });
  await views.getByRole("link", { name: "Setup", exact: true }).click();
  await page.getByLabel("Title", { exact: true }).fill("Curated saga");
  await page
    .getByRole("group", { name: "Save", exact: true })
    .getByRole("button", { name: "Save", exact: true })
    .click();
  await expect(page.getByRole("heading", { name: "Curated saga", exact: true })).toBeVisible();
  await views.getByRole("link", { name: "Content", exact: true }).click();
  await expect(page.getByLabel("Sync mode", { exact: true })).toHaveText("Append");
  await page.getByRole("button", { name: "Condition", exact: true }).click();
  await chooseOption(page.getByLabel("Criteria condition 2 field", { exact: true }), "Year");
  await page.getByLabel("Criteria condition 2 value", { exact: true }).fill("1990");
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeEnabled();
  const modes = page.getByRole("tablist", { name: "Detail modes", exact: true });
  const actions = page.getByRole("group", { name: "Record actions", exact: true });
  await expect(actions.getByRole("button")).toHaveCount(5);
  await expect(actions.getByRole("button", { name: "Export collection" })).toBeVisible();
  await expect(actions.getByRole("button", { name: "Orphan collection" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Danger Zone", exact: true })).toHaveCount(0);
  const sections = page.locator(".detail-sections");
  const boxes = sections.locator(":scope > .detail-tab-row");
  await expect(boxes).toHaveCount(2);
  const lowerBox = await boxes.nth(1).boundingBox();
  await modes.getByRole("tab", { name: "Art", exact: true }).click();
  // Both rows keep their contents in every mode.
  await expect(views).toBeVisible();
  const categories = page.getByRole("tablist", { name: "Art categories", exact: true });
  await categories.getByRole("tab", { name: "Background", exact: true }).click();
  await expect(page).toHaveURL(/\/art\/background$/);
  await expect(page.getByRole("button", { name: "Paste URL & save as background" })).toBeVisible();
  await expect(categories.getByRole("tab", { name: "Background", selected: true })).toBeVisible();
  await modes.getByRole("tab", { name: "Themes", exact: true }).click();
  await expect(page.getByLabel("Search collection themes")).toBeVisible();
  await expect(categories.getByRole("tab", { selected: true })).toHaveCount(0);
  await expect(views).toBeVisible();
  await expect(boxes).toHaveCount(2);
  expect((await boxes.nth(1).boundingBox())?.height).toBe(lowerBox?.height);
  await expect(page.getByRole("button", { name: /^Paste URL/ })).toHaveCount(0);
  await expect(actions.getByRole("button")).toHaveCount(5);
  await modes.getByRole("tab", { name: "Configure", exact: true }).click();
  await views.getByRole("link", { name: "Content", exact: true }).click();
  await expect(page.getByLabel("Criteria condition 2 value", { exact: true })).toHaveValue("1990");
  await expect(page.locator("body")).toHaveJSProperty(
    "scrollWidth",
    await page.locator("body").evaluate((element) => element.clientWidth),
  );
});

test("collection creation uses the selected library and TMDB list sources", async ({ page }) => {
  const detail = collectionDetail({
    id: 12,
    title: "New collection",
    library_ids: ["movies"],
    member_ids: [first.id],
    child_count: 1,
  });
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/library/libraries{,?*}", async (route) =>
    route.fulfill({
      json: [{ id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 2 }],
    }),
  );
  await page.route("**/api/library/items?*", async (route) =>
    route.fulfill({ json: { items: [first, second], total: 2 } }),
  );
  await page.route("**/api/collections*", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path === "/api/collections" && route.request().method() === "POST") {
      expect(route.request().postDataJSON()).toMatchObject({
        title: "New collection",
        rule: {
          libraries: [
            {
              library_id: "movies",
              criteria: {
                conditions: [
                  {
                    kind: "source",
                    operator: "is",
                    source: { type: "tmdb_list", list_ids: [123] },
                  },
                ],
              },
            },
          ],
        },
      });
      await route.fulfill({ json: detail });
    } else if (path === "/api/collections" || path === "/api/collection-groups")
      await route.fulfill({ json: [] });
    else if (path === "/api/collections/capabilities") await route.fallback();
    else await route.fulfill({ json: detail });
  });
  await logIn(page);
  await page.goto("/collections");
  await page.getByRole("button", { name: "Create collection", exact: true }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "New collection", exact: true })).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Movies", exact: true })).toBeChecked();
  // Setup starts with what to create.
  await expect(page.getByText("One collection", { exact: true })).toBeInViewport();
  await page.getByLabel("Title", { exact: true }).fill("New collection");
  await page.getByRole("combobox", { name: "Group", exact: true }).fill("Films");
  await page.getByRole("button", { name: "Condition", exact: true }).click();
  await chooseOption(page.getByLabel("Criteria condition 1 field", { exact: true }), "TMDB list");
  await page.getByLabel("Criteria condition 1 TMDB list IDs", { exact: true }).fill("123");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page).toHaveURL(/collections\/12-new-collection$/);
  await expect(page.getByRole("heading", { name: "New collection", exact: true })).toBeVisible();
});

test("items and collections share record actions and fit a narrow viewport", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 800 });
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/collections/12{,?*}", async (route) =>
    route.fulfill({
      json: collectionDetail({ id: 12, title: "Saga", member_ids: [first.id, second.id] }),
    }),
  );
  await logIn(page);
  for (const [path, deleteLabel, count] of [
    ["/movies/1-alien/art/poster", "Delete item from database", 3],
    // A collection can also be exported and orphaned.
    ["/collections/12-saga", "Delete collection", 5],
  ] as const) {
    await page.goto(path);
    const actions = page.getByRole("group", { name: "Record actions", exact: true });
    await expect(actions.getByRole("button")).toHaveCount(count);
    await expect(actions.getByRole("button").nth(0)).toHaveAttribute(
      "title",
      "Open database record",
    );
    await expect(actions.getByRole("button").nth(1)).toHaveAttribute(
      "title",
      /click to (unmonitor|monitor)$/,
    );
    // Delete comes last, after a collection's Orphan.
    await expect(actions.getByRole("button").last()).toHaveAttribute("title", deleteLabel);
    await expect(page.locator("body")).toHaveJSProperty(
      "scrollWidth",
      await page.locator("body").evaluate((element) => element.clientWidth),
    );
  }
  await page.getByRole("link", { name: "Setup", exact: true }).click();
  await expect(page.getByLabel("Title", { exact: true })).toBeVisible();
  const save = page.getByRole("button", { name: "Save", exact: true });
  await save.scrollIntoViewIfNeeded();
  await expect(save).toBeInViewport();
});

test("Emby collections clearly explain unsupported themes", async ({ page }) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({
        media_servers: mediaServers("emby"),
        collections_supported: true,
        collection_themes_unavailable: "Emby does not support collection themes",
      }),
    }),
  );
  await page.route("**/api/collections/12{,?*}", async (route) =>
    route.fulfill({
      json: collectionDetail({
        id: 12,
        title: "Emby saga",
        theme_unavailable: "Emby does not support collection themes",
      }),
    }),
  );
  await logIn(page);
  await page.goto("/collections/12-emby-saga/themes");
  await expect(
    page.getByText("Emby does not support collection themes", { exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("Search collection themes")).toHaveCount(0);
});

test("groups hide collections until opened, preserve browsing on asset navigation, and offer art without a TMDB ID", async ({
  page,
}) => {
  const grouped = collectionDetail({
    id: 12,
    title: "Grouped saga",
    collection_group: "Weekend",
    member_ids: [first.id],
    library_ids: ["movies"],
  });
  const loose = collectionDetail({ id: 13, title: "Loose saga", member_ids: [second.id] });
  let candidateRequests = 0;
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/collections{,?*}", async (route) =>
    route.fulfill({ json: [grouped, loose] }),
  );
  await page.route("**/api/collections/12{,?*}", async (route) => route.fulfill({ json: grouped }));
  await page.route("**/api/collections/12/art/*/sources{,?*}", async (route) => {
    candidateRequests += 1;
    return route.fulfill({ json: { sources: {}, current_url: null } });
  });
  await logIn(page, "/collections");
  await expect(page.getByRole("button", { name: "Open group Weekend" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Select collection Grouped saga" })).toHaveCount(0);
  await page.getByRole("button", { name: "Open group Weekend" }).click();
  await expect(page.getByRole("button", { name: "Select collection Grouped saga" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Select collection Loose saga" })).toHaveCount(0);
  await page.getByRole("button", { name: "Open art for Grouped saga" }).click();
  await expect(page.getByText(/Set a TMDB collection ID to browse its artwork too/)).toBeVisible();
  await page.getByRole("tab", { name: "Background", exact: true }).click();
  await expect(page.getByText(/Set a TMDB collection ID to browse its artwork too/)).toBeVisible();
  // Without a TMDB collection there is still art to generate, so both tabs ask.
  await expect.poll(() => candidateRequests).toBe(2);
  await page.reload();
  if (await page.getByRole("button", { name: "Toggle sidebar" }).isVisible())
    await page.getByRole("button", { name: "Toggle sidebar" }).click();
  await expect(page.getByRole("button", { name: "Select collection Grouped saga" })).toBeVisible();
  await page.getByRole("button", { name: "Back to results" }).click();
  await expect(page.getByRole("button", { name: "Open group Weekend" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Select collection Grouped saga" })).toHaveCount(0);
});

test("creating again opens a fresh draft and multiple libraries require a choice", async ({
  page,
}) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/library/libraries{,?*}", async (route) =>
    route.fulfill({
      json: [
        { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 1 },
        { id: "other", title: "Other", media_type: "movie", server_id: 1, count: 1 },
      ],
    }),
  );
  await page.route("**/api/collections{,?*}", async (route) => route.fulfill({ json: [] }));
  await logIn(page, "/collections");
  await page.getByRole("button", { name: "Create collection", exact: true }).click();
  await expect(page.getByRole("checkbox", { name: "Other", exact: true })).not.toBeChecked();
  await page.getByLabel("Title", { exact: true }).fill("Unsaved collection");
  if (await page.getByRole("button", { name: "Toggle sidebar" }).isVisible())
    await page.getByRole("button", { name: "Toggle sidebar" }).click();
  await page.getByRole("button", { name: "Create collection", exact: true }).click();
  await expect(page.getByLabel("Title", { exact: true })).toHaveValue("");
  await expect(page.getByRole("checkbox", { name: "Other", exact: true })).not.toBeChecked();
});

test("a franchise set shares Setup and saves its library, group and schedule", async ({ page }) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/library/libraries{,?*}", async (route) =>
    route.fulfill({
      json: [
        { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 2 },
        { id: "other", title: "Other movies", media_type: "movie", server_id: 1, count: 3 },
      ],
    }),
  );
  await page.route("**/api/collection-groups{,?*}", async (route) => route.fulfill({ json: [] }));
  await page.route("**/api/collections{,?*}", async (route) => route.fulfill({ json: [] }));
  let saves = 0;
  await page.route("**/api/collection-groups/*", async (route) => {
    if (route.request().method() === "PUT") {
      const body = route.request().postDataJSON();
      expect(body).toMatchObject({
        active_start_mmdd: "12-01",
        active_end_mmdd: "01-05",
        visible_home: true,
        generator: {
          dimension: "franchise",
          library_ids: ["other"],
          strip_suffix: " Collection",
          exclude: ["10", "20"],
        },
      });
      expect(new URL(route.request().url()).pathname).toBe("/api/collection-groups/Franchises");
      saves++;
      return route.fulfill({ json: body });
    }
    return route.fulfill({ json: { visible_home: true } });
  });
  await logIn(page, "/collections/new");
  const setup = page.getByRole("region", { name: "Collection setup", exact: true });
  await setup.getByLabel("Title", { exact: true }).fill("Unsaved single collection");
  await setup.getByRole("checkbox", { name: "Other movies", exact: true }).check();
  await setup.getByText("One per value", { exact: true }).click();
  await expect(page.getByRole("navigation", { name: "Configure sections" })).toHaveCount(0);
  const submit = page.getByRole("button", { name: "Save", exact: true });
  await chooseOption(page.getByLabel(/^Split by/), "TMDB franchises");
  // Split by names the group, and fills in what suits franchises.
  await expect(setup.getByLabel(/^Group/)).toHaveValue("TMDB franchises");
  await setup.getByLabel(/^Group/).fill("Franchises");
  await page.getByLabel("Trailing text to remove", { exact: true }).fill(" Collection");
  await page.getByLabel(/^Skip these values/).fill("10, 20");
  await page.getByRole("button", { name: "Active dates", exact: true }).click();
  await page.getByLabel(/^Active from/).fill("12-01");
  await page.getByLabel(/^Active until/).fill("01-05");
  await setup.getByText("One collection", { exact: true }).click();
  await expect(setup.getByLabel("Title", { exact: true })).toHaveValue("Unsaved single collection");
  await setup.getByText("One per value", { exact: true }).click();
  await expect(page.getByLabel(/^Active from/)).toHaveValue("12-01");
  await expect(page.locator("body")).toHaveJSProperty(
    "scrollWidth",
    await page.locator("body").evaluate((element) => element.clientWidth),
  );
  await submit.click();
  // The path names the group; the sidebar lists it without repeating it in the query.
  await expect
    .poll(() => page.url().replace(/^https?:\/\/[^/]+/, ""))
    .toBe("/collections/groups/Franchises");
  expect(saves).toBe(1);
});

test("smart collections combine list sources and live criteria", async ({ page }) => {
  await page.route("**/api/collections/recommend-kind", async (route) =>
    route.fulfill({ json: { kind: "smart", reason: "Plex filters every condition natively." } }),
  );
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/library/libraries{,?*}", async (route) =>
    route.fulfill({
      json: [{ id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 2 }],
    }),
  );
  const detail = collectionDetail({
    id: 12,
    title: "Unwatched favorites",
    library_ids: ["movies"],
    kind: "smart",
  });
  let created = false;
  // Creating posts to the list's own URL.
  await page.route("**/api/collections{,?*}", async (route) => {
    if (route.request().method() !== "POST") return route.fulfill({ json: [] });
    expect(route.request().postDataJSON()).toMatchObject({
      title: "Unwatched favorites",
      collection_filtering: "user",
      active_start_mmdd: "12-01",
      active_end_mmdd: "01-05",
      rule: {
        smart: true,
        libraries: [
          {
            library_id: "movies",
            criteria: {
              mode: "all",
              conditions: [
                {
                  kind: "source",
                  operator: "is",
                  source: { type: "mdblist", identifiers: ["first/list", "second/list"] },
                },
                { kind: "field", field: "unplayed", operator: "is", value: true },
              ],
            },
          },
        ],
      },
    });
    created = true;
    return route.fulfill({ json: detail });
  });
  await page.route("**/api/collections/12{,?*}", async (route) => route.fulfill({ json: detail }));
  await logIn(page, "/collections/new");
  await page.getByLabel("Title", { exact: true }).fill("Unwatched favorites");
  await page.getByRole("combobox", { name: "Group", exact: true }).fill("Films");
  await page.getByText("Smart", { exact: true }).click();
  await page.getByRole("button", { name: "Condition", exact: true }).click();
  await chooseOption(page.getByLabel("Criteria condition 1 field", { exact: true }), "MDBList");
  const lists = page.getByLabel("Criteria condition 1 MDBList lists", { exact: true });
  await lists.pressSequentially("first/list, second/list");
  await expect(lists).toHaveValue("first/list, second/list");
  await page.getByRole("button", { name: "Condition", exact: true }).click();
  await chooseOption(page.getByLabel("Criteria condition 2 field", { exact: true }), "Unplayed");
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await chooseOption(
    page.getByRole("combobox", { name: "Collection filtering", exact: true }),
    "User's library",
  );
  await page.getByRole("button", { name: "Active dates", exact: true }).click();
  await page.getByLabel(/^Active from/).fill("12-01");
  await page.getByLabel(/^Active until/).fill("01-05");
  await expect(page.getByLabel("Search members", { exact: true })).toHaveCount(0);
  await expect(page.locator("body")).toHaveJSProperty(
    "scrollWidth",
    await page.locator("body").evaluate((element) => element.clientWidth),
  );
  const submit = page
    .getByRole("group", { name: "Save", exact: true })
    .getByRole("button", { name: "Save", exact: true });
  await submit.scrollIntoViewIfNeeded();
  await submit.click();
  await expect(page).toHaveURL(/collections\/12-unwatched-favorites$/);
  expect(created).toBe(true);
});

test("a group opens from the sidebar as a page, and saves its defaults apart from its collections", async ({
  page,
}) => {
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/collection-groups{,?*}", async (route) =>
    route.fulfill({ json: [{ name: "Weekend", set: null }] }),
  );
  let saved: unknown = null;
  await page.route("**/api/collection-groups/*", async (route) => {
    if (route.request().method() === "PUT") saved = route.request().postDataJSON();
    return route.fulfill({
      json: saved ?? { sort_title_format: "01_{title}", summary_format: null },
    });
  });
  await page.route("**/api/collections{,?*}", async (route) =>
    route.fulfill({
      json: [collectionDetail({ id: 12, title: "Grouped saga", collection_group: "Weekend" })],
    }),
  );
  await logIn(page, "/collections");
  await page.getByRole("button", { name: "Open group Weekend" }).click();
  await expect(page).toHaveURL(/\/collections\/groups\/Weekend$/);
  // The sidebar opens the group, listing its collections; on a phone it stays in front.
  await expect(page.getByRole("button", { name: "Select collection Grouped saga" })).toBeVisible();
  await page.getByRole("button", { name: "Configure group Weekend" }).click();
  // Members opens on request, as every section but Setup and Content does.
  await page.getByRole("button", { name: "Members", exact: true }).click();
  const members = page.getByRole("list", { name: "Collections in the group" });
  await expect(members.getByRole("button", { name: /Grouped saga/ })).toBeVisible();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  await page.getByRole("textbox", { name: "Sort title", exact: true }).fill("02_{title}");
  await expect(page.locator("body")).toHaveJSProperty(
    "scrollWidth",
    await page.locator("body").evaluate((element) => element.clientWidth),
  );
  // With no notification showing, the buttons sit centred in the footer.
  const [above, below] = await page
    .getByRole("group", { name: "Save", exact: true })
    .evaluate((row) => {
      const footer = row.closest("footer")!;
      const border = Number.parseFloat(getComputedStyle(footer).borderTopWidth);
      const outer = footer.getBoundingClientRect();
      const inner = row.getBoundingClientRect();
      return [inner.top - outer.top - border, outer.bottom - inner.bottom];
    });
  expect(above).toBe(below);
  const scroller = page.locator(".detail-scroll");
  const before = await scroller.boundingBox();
  // Enter saves with Save, the form's first submit button, though the page's footer holds it.
  await page.getByRole("textbox", { name: "Sort title", exact: true }).press("Enter");
  // Saving writes in Overture alone; the group's next sync sends it.
  await expect(
    page.getByText('Saved "Weekend". Its collections get it with their next sync.'),
  ).toBeVisible();
  await expect.poll(() => saved).toMatchObject({ sort_title_format: "02_{title}" });
  // Save stays in view, with the notification above it rather than over it, moving nothing.
  expect(await scroller.boundingBox()).toEqual(before);
  const saveRow = page.getByRole("group", { name: "Save", exact: true });
  await expect(saveRow).toBeInViewport({ ratio: 1 });
  await expectNotificationsAbove(page, saveRow);
  // The bar ends the panel below the scrolling page, at its end too: nothing shows below it.
  const gaps = await saveRow.evaluate((row) => {
    const panel = row.closest("main")!;
    const page = panel.querySelector(".detail-scroll")!;
    const gap = () =>
      panel.getBoundingClientRect().bottom - row.closest("footer")!.getBoundingClientRect().bottom;
    const top = gap();
    page.scrollTop = page.scrollHeight;
    return [top, gap()];
  });
  expect(gaps).toEqual([0, 0]);
});

test("deleting a group from its page asks what happens to its collections", async ({ page }) => {
  const grouped = collectionDetail({ id: 12, title: "Grouped saga", collection_group: "Weekend" });
  await page.route("**/api/settings", async (route) =>
    route.fulfill({
      json: appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    }),
  );
  await page.route("**/api/collections{,?*}", async (route) => route.fulfill({ json: [grouped] }));
  // Its collections can move to any other group.
  await page.route("**/api/collection-groups{,?*}", async (route) =>
    route.fulfill({
      json: [
        { name: "Films", set: null },
        { name: "Weekend", set: null },
      ],
    }),
  );
  await logIn(page, "/collections/groups/Weekend");
  // A group's link opens it in the sidebar too, whose heading shows its page on a phone.
  await page.getByRole("button", { name: "Configure group Weekend" }).click();
  await page.getByRole("button", { name: "Delete group" }).click();

  const confirm = page.getByRole("dialog", { name: 'Delete group "Weekend"?' });
  await expect(confirm.getByRole("radio", { name: "Move them to Films" })).toHaveCount(1);
});
