import type { Locator, Page } from "@playwright/test";
import { expect, logIn, test } from "./fixtures";
import { mediaItem, mediaSummary } from "../helpers/fixtures";

/** The colour the theme gives a status tone, as the browser computes it. */
async function toneColour(page: Page, tone: "success" | "warning" | "danger") {
  return page.evaluate((name) => {
    const probe = document.createElement("span");
    probe.style.color = `var(--${name})`;
    document.body.append(probe);
    const colour = getComputedStyle(probe).color;
    probe.remove();
    return colour;
  }, tone);
}

/** The one status icon a tab or badge shows, and the colour it is drawn in. */
async function expectTone(page: Page, holder: Locator, tone: "success" | "warning" | "danger") {
  const icon = holder.locator(".status-icon:visible, :scope.item-badge");
  await expect(icon).toHaveCount(1);
  await expect(icon).toHaveCSS("color", await toneColour(page, tone));
}

test("status colours stay true in the sidebar and the detail panel, after taps too", async ({
  page,
  isMobile,
}) => {
  const assets = {
    poster: { status: "complete" as const, url: "https://images.test/poster.jpg" },
    background: { status: "missing" as const },
    theme: { status: "missing" as const },
  };
  const summary = mediaSummary({ id: 1, title: "Alien", art_status: "partial", assets });
  await page.route("**/api/library/items?*", async (route) =>
    route.fulfill({ json: { items: [summary], total: 1 } }),
  );
  await page.route("**/api/library/items/1", async (route) =>
    route.fulfill({ json: mediaItem({ id: 1, title: "Alien", art_status: "partial", assets }) }),
  );
  await page.route("**/api/library/items/1/art/*/sources*", async (route) =>
    route.fulfill({ json: { sources: {} } }),
  );
  await page.route("**/api/art/removal-options", async (route) =>
    route.fulfill({
      json: {
        forget: { count: 1 },
        delete_file: { count: 0, unavailable: "There is no local file" },
        delete_from_server: { count: 0, unavailable: "No server holds it" },
      },
    }),
  );
  await logIn(page, "/movies/1-alien/art/poster");

  const tab = (name: string) =>
    page.locator(".status-tab").filter({ has: page.getByRole("tab", { name, exact: true }) });
  const poster = tab("Poster");
  await expect(poster).toBeVisible();
  await expectTone(page, poster, "success");
  await expectTone(page, tab("Background"), "danger");
  await expectTone(page, tab("Art"), "warning");
  await expectTone(page, tab("Themes"), "danger");

  // A tap leaves a touch screen's hover where it landed; the open tab's
  // status must not turn into its clear button's cross.
  await page.getByRole("tab", { name: "Poster", exact: true }).click();
  await expectTone(page, poster, "success");
  const clearPoster = page.getByRole("button", { name: "Clear poster" });
  if (isMobile) {
    // Only the open tab's icon clears; another tab's opens it.
    await page.getByRole("tab", { name: "Background", exact: true }).click();
    await expect(clearPoster).toBeHidden();
    await poster.locator(".status-icon").click();
    await expect(page.getByRole("tab", { name: "Poster", exact: true })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  } else {
    // A pointer that hovers sees the icon turn into a cross.
    await clearPoster.hover();
    await expect(poster.locator(".status-icon:visible")).toHaveCount(0);
    await page.getByRole("tab", { name: "Background", exact: true }).hover();
  }
  await expectTone(page, poster, "success");
  await clearPoster.click();
  const removal = page.getByRole("dialog", { name: "Remove the poster?" });
  await expect(removal).toBeVisible();
  await removal.getByRole("button", { name: "Cancel" }).click();
  await expectTone(page, poster, "success");
  if (isMobile) await page.getByLabel("Toggle sidebar").click();

  await expectTone(page, page.getByRole("button", { name: "Open art for Alien" }), "warning");
  await expectTone(page, page.getByRole("button", { name: "Open themes for Alien" }), "danger");
});
