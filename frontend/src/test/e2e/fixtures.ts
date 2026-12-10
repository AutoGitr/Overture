import {
  test as base,
  expect,
  type Locator,
  type Page,
  type WebSocketRoute,
} from "@playwright/test";
import type {
  ContributionIssue,
  FolderRootsResponse,
  JobLogPage,
  PresetGallery,
  PresetUses,
  SavedFilterRead,
  ThemeSearchResponse,
} from "../../generated/rest/types.gen";
import {
  appSettings,
  collectionCapabilities,
  mediaItem,
  mediaSummary,
  realtimeSnapshot as snapshotFixture,
} from "../helpers/fixtures";

export const epoch = "e2e";
export const realtimeSnapshot = snapshotFixture({
  epoch,
  server_time: new Date().toISOString(),
});
const catalogStatus = realtimeSnapshot.catalog_status;

/** The app's live connection, driven from the test. */
export type Realtime = {
  emit: (message: unknown) => void;
  setSnapshot: (snapshot: unknown) => void;
  close: (options: { code: number; reason: string }) => Promise<void>;
};

/**
 * A signed-out backend holding one movie and one show. Every test starts with
 * it; a test overrides a route by registering its own, which takes precedence.
 */
// eslint-disable-next-line @typescript-eslint/no-invalid-void-type -- Playwright types a fixture that gives no value as void, so `use()` takes no argument
export const test = base.extend<{ backend: void; realtime: Realtime }>({
  realtime: [
    async ({ page }, use) => {
      let snapshot: unknown = realtimeSnapshot;
      /** The app's latest connection. */
      let socket: WebSocketRoute | undefined;
      /** The connection that has its snapshot, and so takes live events. */
      let synced: WebSocketRoute | undefined;
      /** Events emitted before then, sent right after the snapshot, as the
       * server would order them. */
      const pending: string[] = [];
      let connected: (route: WebSocketRoute) => void;
      const firstConnection = new Promise<WebSocketRoute>((resolve) => {
        connected = resolve;
      });

      await page.routeWebSocket("**/ws", (route) => {
        socket = route;
        synced = undefined;
        connected(route);
        route.onMessage((data) => {
          if (JSON.parse(String(data)).event !== "client.resync") return;
          route.send(
            JSON.stringify({
              epoch,
              sequence: 0,
              event: "realtime.snapshot",
              data: snapshot,
            }),
          );
          synced = route;
          for (const message of pending.splice(0)) route.send(message);
        });
      });

      await use({
        setSnapshot: (value) => {
          snapshot = value;
        },
        emit: (message) => {
          const payload = JSON.stringify(message);
          if (synced) synced.send(payload);
          else pending.push(payload);
        },
        close: async (options) => {
          await (socket ?? (await firstConnection)).close(options);
        },
      });
    },
    { auto: true },
  ],
  backend: [
    async ({ page, context }, use) => {
      const pageErrors: string[] = [];
      page.on("pageerror", (error) => {
        pageErrors.push(error.message);
      });
      let authenticated = false;
      // Page routes take precedence, so this answers only what no other route
      // does. On the context it also catches the service worker's requests, so
      // the preview server never proxies one to a backend that may be running.
      await context.route("**/api/**", async (route) =>
        route.fulfill({ status: 404, json: { detail: "Not mocked" } }),
      );
      await page.route("**/api/auth/config", async (route) =>
        route.fulfill({
          json: {
            auth_mode: "password",
            oidc_enabled: false,
            display_name: "Sign in with SSO",
            auto_login: false,
          },
        }),
      );
      await page.route("**/api/auth/me", async (route) =>
        route.fulfill({ json: { authenticated } }),
      );
      await page.route("**/api/auth/login", async (route) => {
        authenticated = true;
        return route.fulfill({ json: { authenticated: true } });
      });
      await page.route("**/api/auth/logout", async (route) => {
        authenticated = false;
        return route.fulfill({ json: { status: "ok", redirect_url: "/login?autologin=0" } });
      });
      await page.route("**/api/library/items{,?*}", async (route) => {
        const movies = new URL(route.request().url()).searchParams.get("media_type") === "movie";
        return route.fulfill({
          json: {
            items: [
              mediaSummary(
                movies
                  ? { id: 1, title: "Alien", media_type: "movie", year: 1979 }
                  : { id: 2, title: "Twin Peaks", media_type: "show", year: 1990 },
              ),
            ],
            total: 1,
          },
        });
      });
      // A reload empties the query cache, so the open item is fetched on its own.
      await page.route(/\/api\/library\/items\/\d+$/, async (route) => {
        const id = Number(new URL(route.request().url()).pathname.split("/").pop());
        return route.fulfill({
          json: mediaItem(
            id === 2
              ? { id: 2, title: "Twin Peaks", media_type: "show", year: 1990 }
              : {
                  id,
                  title: id === 1 ? "Alien" : `Item ${id}`,
                  media_type: "movie",
                  year: 1979,
                },
          ),
        });
      });
      await page.route("**/api/settings", async (route) =>
        route.fulfill({ json: appSettings({ workflow: "art", auto_match_art: false }) }),
      );
      await page.route("**/api/collections/defaults{,?*}", async (route) =>
        route.fulfill({ json: {} }),
      );
      await page.route("**/api/collection-groups{,?*}", async (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/collection-groups/*", async (route) => route.fulfill({ json: {} }));
      await page.route("**/api/collections/capabilities{,?*}", async (route) =>
        route.fulfill({ json: collectionCapabilities() }),
      );
      await page.route("**/api/library/libraries{,?*}", async (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/assets/schedules", async (route) => route.fulfill({ json: [] }));
      await page.route("**/api/media-server/libraries", async (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/media-server/links", async (route) => route.fulfill({ json: [] }));
      await page.route("**/api/collections/field-values?*", async (route) =>
        route.fulfill({ json: [] }),
      );
      await page.route("**/api/sync/schedules", async (route) => route.fulfill({ json: [] }));
      await page.route("**/api/library/items/*/art/*/sources**", async (route) =>
        route.fulfill({ json: { current_url: null, sources: {} } }),
      );
      await page.route("**/api/catalog/status", async (route) =>
        route.fulfill({ json: catalogStatus }),
      );
      await page.route("**/api/catalog/items/*/record", async (route) =>
        route.fulfill({ json: { found: false } }),
      );
      await page.route("**/api/catalog/items/*/sources", async (route) =>
        route.fulfill({ json: { found: false, item: null, seasons: [] } }),
      );
      await page.route("**/api/catalog/sync", async (route) =>
        route.fulfill({ json: { status: "started" } }),
      );
      await page.route("**/api/realtime/snapshot", async (route) =>
        route.fulfill({ json: realtimeSnapshot }),
      );
      await page.route("**/api/library/folder-roots", async (route) =>
        route.fulfill({ json: { movies: [], shows: [] } satisfies FolderRootsResponse }),
      );
      await page.route("**/api/job-snapshots/log/*", async (route) => {
        const runId = new URL(route.request().url()).pathname.split("/").at(-1) ?? "";
        return route.fulfill({
          json: { items: [], offset: 0, run_id: runId, total: 0 } satisfies JobLogPage,
        });
      });
      await page.route("**/api/themes/search?**", async (route) =>
        route.fulfill({ json: { results: [] } satisfies ThemeSearchResponse }),
      );
      // The collection editor reads these. A live-data resync refetches every
      // active query, so a 404 here reports "Live updates failed" over the page.
      await page.route("**/api/collections/presets{,?*}", async (route) =>
        route.fulfill({
          json: { error: null, generated_at: null, presets: [] } satisfies PresetGallery,
        }),
      );
      await page.route("**/api/collections/presets/uses{,?*}", async (route) =>
        route.fulfill({ json: { error: null, uses: [] } satisfies PresetUses }),
      );
      await page.route("**/api/collections/presets/issue{,?*}", async (route) =>
        route.fulfill({
          json: { notes: [], reason: null, url: null } satisfies ContributionIssue,
        }),
      );
      await page.route("**/api/library/filters/saved{,?*}", async (route) =>
        route.fulfill({ json: [] satisfies SavedFilterRead[] }),
      );
      await use();
      expect(pageErrors, "Uncaught browser exceptions").toEqual([]);
    },
    { auto: true },
  ],
});

export async function logIn(page: Page, url = "/") {
  await page.goto(url);
  await page.getByLabel("Password").fill("password");
  await page.getByRole("button", { name: "Sign In" }).click();
  await expect(startupLoader(page)).toHaveCount(0);
}

export function startupLoader(page: Page) {
  return page.getByRole("status", { name: "Loading Overture" });
}

/** Open a `Select` combobox and pick the named option. */
export async function chooseOption(control: Locator, option: string | RegExp) {
  await control.click();
  await control
    .page()
    .getByRole("option", { name: option, exact: typeof option === "string" })
    .click();
}

/** Assert the exact path, with no hash, once the app has navigated there. */
export async function assertRoute(page: Page, expectedPath: string) {
  await expect(page).toHaveURL(
    new RegExp(String.raw`${expectedPath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:\?[^#]*)?$`),
  );
  expect(new URL(page.url()).pathname).toBe(expectedPath);
  expect(new URL(page.url()).hash).toBe("");
}

/** Assert the notifications sit in the window's right corner, wholly above the open surface's buttons. */
export async function expectNotificationsAbove(page: Page, buttons: Locator) {
  // The stack of notifications, inside the room the region keeps for their shadows.
  const stack = await page
    .getByRole("region", { name: "Notifications" })
    .evaluate((region) => region.firstElementChild!.getBoundingClientRect().toJSON() as DOMRect);
  const row = await buttons.boundingBox();
  expect(row).not.toBeNull();
  expect(page.viewportSize()!.width - stack.right).toBeLessThanOrEqual(16);
  // Right above: the corner's gap, the bar's padding and its border, no more.
  const gap = row!.y - stack.bottom;
  expect(gap).toBeGreaterThanOrEqual(0);
  expect(gap).toBeLessThanOrEqual(32);
}

export { expect } from "@playwright/test";
