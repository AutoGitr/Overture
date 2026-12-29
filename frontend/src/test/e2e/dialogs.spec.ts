import { expect, logIn, test, expectNoOverflow } from "./fixtures";

test("dropdown triggers follow the accent colour when open and Escape closes the list first", async ({
  page,
}) => {
  await logIn(page);
  const accent = "rgb(72, 164, 218)";
  await page.evaluate((colour) => {
    document.documentElement.style.setProperty("--accent", colour);
  }, accent);

  await page.getByLabel("Open menu").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const control = page.getByRole("combobox", { name: "Aspect ratio control" });
  await control.click();
  await expect(control).toHaveCSS("border-color", accent);
  await expect(page.getByRole("listbox", { name: "Options" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("listbox")).toHaveCount(0);
  await expect(page.getByRole("dialog", { name: "Settings" })).toBeVisible();
});

test("the header menu closes on Escape, on a press outside and on its own button", async ({
  page,
}) => {
  await logIn(page);
  const button = page.getByLabel("Open menu");
  const option = page.getByRole("button", { name: "Settings", exact: true });

  await button.click();
  await expect(option).toBeInViewport({ ratio: 1 });
  await page.keyboard.press("Escape");
  await expect(option).toBeHidden();
  await expect(button).toBeFocused();

  await button.click();
  await button.click();
  await expect(option).toBeHidden();

  await button.click();
  await page.mouse.click(5, page.viewportSize()!.height - 5);
  await expect(option).toBeHidden();
});

test("a list opens on the side that holds it, beside its control, and hides with it", async ({
  page,
}) => {
  await page.setViewportSize({ width: page.viewportSize()!.width, height: 360 });
  await logIn(page);
  await page.getByLabel("Open menu").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const control = page.getByRole("combobox", { name: "Aspect ratio control" });
  const list = page.getByRole("listbox");
  const place = async (block: "start" | "end") => {
    await control.evaluate((element, at) => element.scrollIntoView({ block: at }), block);
    // click() may first scroll a control at the edge to the middle.
    await control.dispatchEvent("click");
    await expect(list).toBeInViewport({ ratio: 1 });
    const [controlBox, listBox] = [await control.boundingBox(), await list.boundingBox()];
    return { top: controlBox!.y, bottom: controlBox!.y + controlBox!.height, list: listBox! };
  };

  const below = await place("start");
  expect(below.list.y).toBeCloseTo(below.bottom + 2, 0);
  // Pressing the button of an open list closes it.
  await control.click();
  await expect(list).toHaveCount(0);

  const above = await place("end");
  expect(above.list.y + above.list.height).toBeCloseTo(above.top - 2, 0);

  // Scrolled out of its dialog, the control takes the list out of sight.
  await page.locator("dialog .popup-body").evaluate((body) => body.scrollTo(0, body.scrollHeight));
  await expect(control).not.toBeInViewport();
  await expect(list).not.toBeInViewport();
});

test("filter range limits share a row without overflowing", async ({ page }) => {
  await logIn(page);
  await page.getByRole("button", { name: "Open filters" }).click();
  const dialog = page.getByRole("dialog", { name: "Filters & operations" });
  await expect(dialog).toBeVisible();
  await page.evaluate(async () => document.fonts.ready);

  for (const range of ["width (px)", "length (s)"]) {
    const min = dialog.getByRole("spinbutton", { name: `Min ${range}` });
    const max = dialog.getByRole("spinbutton", { name: `Max ${range}` });
    await min.scrollIntoViewIfNeeded();
    await expect(min).toBeVisible();
    await expect(max).toBeVisible();
    const minBox = await min.boundingBox();
    const maxBox = await max.boundingBox();
    expect(minBox).not.toBeNull();
    expect(maxBox).not.toBeNull();
    expect(minBox!.y).toBeCloseTo(maxBox!.y, 0);
    expect(minBox!.x + minBox!.width).toBeLessThan(maxBox!.x);
    expect(maxBox!.x + maxBox!.width).toBeLessThanOrEqual(page.viewportSize()!.width);
  }
});

test("dialogs isolate keyboard focus and restore the opener", async ({ page }) => {
  await logIn(page);
  const opener = page.getByLabel("Open menu");
  await opener.click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "Settings" });
  await expect(dialog).toBeVisible();
  await expect(dialog).toHaveAttribute("aria-modal", "true");
  const close = dialog.getByRole("button", { name: "Close popup" });
  await expect(close).toBeFocused();
  await page.keyboard.press("Tab");
  // Workflow comes first, as the setting the rest depend on; its section folds.
  await expect(dialog.getByRole("button", { name: /^Workflow/ })).toBeFocused();
  await page.keyboard.press("Shift+Tab");
  await expect(close).toBeFocused();
  // Native dialogs allow access to browser controls, but not background content.
  await page.keyboard.press("Shift+Tab");
  await expect(opener).not.toBeFocused();
  await page.keyboard.press("Tab");
  await expect(close).toBeFocused();
  await opener.evaluate((button: HTMLButtonElement) => button.focus());
  await expect(close).toBeFocused();
  await page.evaluate(async () => document.fonts.ready);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(opener).toBeFocused();
});

test("all popups stay strictly inside the viewport and prevent overlay scrolling", async ({
  page,
}) => {
  await page.route(/\/api\/backups/, async (route) => {
    if (route.request().url().includes("/schedule")) {
      return route.fulfill({
        json: {
          enabled: false,
          cron_expression: "0 0 * * *",
          retention: { latest: 3, daily: 0, weekly: 0, monthly: 0, upgrades: 3 },
        },
      });
    }
    return route.fulfill({ json: { backups: [] } });
  });
  // The OvertureDB popup is offered only while OvertureDB is on.
  await page.route(/\/api\/catalog\/status/, async (route) =>
    route.fulfill({
      json: {
        enabled: true,
        last_sync: null,
        last_stats: null,
      },
    }),
  );
  await logIn(page);
  const viewport = page.viewportSize()!;

  for (const dialogTitle of [
    "Settings",
    "Backup",
    "Statistics",
    "OvertureDB",
    "Filters & operations",
  ]) {
    if (dialogTitle === "Filters & operations") {
      await page.getByRole("button", { name: "Open filters", exact: true }).click();
    } else {
      await page.getByLabel("Open menu").click();
      await page.getByRole("button", { name: dialogTitle, exact: true }).click();
    }
    const dialog = page.getByRole("dialog", { name: dialogTitle, exact: true });
    await expect(dialog).toBeVisible();
    await page.evaluate(async () => document.fonts.ready);

    const content = dialog.locator(".popup-content");
    const header = dialog.locator(".popup-header");
    const box = await content.boundingBox();
    const headerBox = await header.boundingBox();

    expect(box).not.toBeNull();
    expect(headerBox).not.toBeNull();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.y).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(viewport.width);
    expect(box!.y + box!.height).toBeLessThanOrEqual(viewport.height);
    expect(headerBox!.y).toBeGreaterThanOrEqual(0);
    // Every popup keeps a gutter and is centred, whatever its height.
    expect(box!.x).toBeGreaterThan(0);
    expect(box!.x + box!.width).toBeLessThan(viewport.width);
    expect(box!.y).toBeGreaterThan(0);
    expect(box!.y + box!.height).toBeLessThan(viewport.height);
    expect(box!.y + box!.height / 2).toBeCloseTo(viewport.height / 2, 0);
    const body = dialog.locator(".popup-body");
    await expectNoOverflow(body);

    // Verify dialog overlay is not scrollable
    await dialog.evaluate((el: HTMLElement) => {
      el.scrollTop = 500;
    });
    const dialogScroll = await dialog.evaluate((el: HTMLElement) => el.scrollTop);
    expect(dialogScroll).toBe(0);

    if (dialogTitle === "Settings") {
      for (const name of [
        "Sync mode",
        "Minimum members",
        "Below minimum",
        "Sort",
        "When inactive",
      ]) {
        const control = dialog.getByLabel(name, { exact: true });
        await control.scrollIntoViewIfNeeded();
        const row = control.locator("xpath=ancestor::div[contains(@class, 'field-row')]");
        const labelBox = await row.locator(".row-label").boundingBox();
        const controlBox = await control.boundingBox();
        expect(labelBox).not.toBeNull();
        expect(controlBox).not.toBeNull();
        expect(
          Math.abs(labelBox!.y + labelBox!.height / 2 - (controlBox!.y + controlBox!.height / 2)),
        ).toBeLessThan(8);
      }
    } else if (dialogTitle === "Filters & operations") {
      for (const name of ["Monitor status", "Art complete", "Theme complete"]) {
        const radios = dialog.getByRole("radiogroup", { name, exact: true });
        // Every option reads in full: none is cut off with an ellipsis.
        const clipped = await radios
          .locator("span")
          .evaluateAll(
            (spans) => spans.filter((span) => span.scrollWidth > span.clientWidth).length,
          );
        expect(clipped).toBe(0);
      }
    }

    await dialog.getByRole("button", { name: "Close popup" }).click();
    await expect(dialog).toHaveCount(0);
  }
});

test("a confirmation stays a small dialog on every screen", async ({ page }) => {
  await logIn(page);
  await page.getByRole("button", { name: "Open filters" }).click();
  await page.getByRole("button", { name: /^Delete from Overture/ }).click();
  const confirm = page.getByRole("dialog", { name: /^Delete 1 filtered/ });
  await expect(confirm).toBeVisible();

  const box = (await confirm.locator(".popup-content").boundingBox())!;
  const viewport = page.viewportSize()!;
  expect(box.x).toBeGreaterThan(0);
  expect(box.x + box.width).toBeLessThan(viewport.width);
  expect(box.height).toBeLessThan(viewport.height / 2);
  await confirm.getByRole("button", { name: "Cancel" }).click();
  await expect(confirm).toHaveCount(0);
});

test("short screens give popups nearly all their safe height and scroll content behind fixed controls", async ({
  page,
}) => {
  await page.setViewportSize({ width: 640, height: 320 });
  await logIn(page);
  await page.evaluate(() => {
    document.documentElement.style.setProperty("--safe-area-top", "12px");
    document.documentElement.style.setProperty("--safe-area-bottom", "18px");
  });
  await page.getByRole("button", { name: "Assets", exact: true }).click();
  const operations = page.getByRole("dialog", { name: "Operations", exact: true });
  const tabs = operations.getByRole("tablist", { name: "Operation modes" });
  const tabBox = await tabs.boundingBox();
  // Inside the 12px and 18px safe areas, with a 2dvh margin on a 320px screen.
  const fillsSafeHeight = async (dialog: typeof operations) => {
    const box = (await dialog.locator(".popup-content").boundingBox())!;
    expect(box.y).toBeCloseTo(12 + 6.4, 0);
    expect(box.height).toBeCloseTo(320 - 12 - 18 - 2 * 6.4, 0);
  };
  await fillsSafeHeight(operations);
  const body = operations.locator(".popup-body");
  await body.evaluate((element) => {
    element.scrollTop = element.scrollHeight;
  });
  expect(await body.evaluate((element) => element.scrollTop)).toBeGreaterThan(0);
  expect(await tabs.boundingBox()).toEqual(tabBox);
  await expect(operations.getByRole("button", { name: "Run now", exact: true })).toBeInViewport();
  await operations.getByRole("button", { name: "Close popup" }).click();
  await page.getByLabel("Open menu").click();
  await page.getByRole("button", { name: "Settings", exact: true }).click();
  const settings = page.getByRole("dialog", { name: "Settings", exact: true });
  await fillsSafeHeight(settings);
  await expect(settings.getByRole("button", { name: "Save", exact: true })).toBeInViewport();
});
