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

export { expect };

export const epoch = "e2e";
export const realtimeSnapshot = snapshotFixture({
  epoch,
  server_time: new Date().toISOString(),
});
const catalogStatus = realtimeSnapshot.catalog_status;

/** The app's live connection, driven from the test. */
export interface Realtime {
  emit(message: unknown): void;
  setSnapshot(snapshot: unknown): void;
  close(options: { code: number; reason: string }): Promise<void>;
}

/**
 * A signed-out backend holding one movie and one show. Every test starts with
 * it; a test overrides a route by registering its own, which takes precedence.
 */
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
      let authenticated = false;
      // Page routes take precedence, so this answers only what no other route
      // does. On the context it also catches the service worker's requests, so
      // the preview server never proxies one to a backend that may be running.
      await context.route("**/api/**", (route) =>
        route.fulfill({ status: 404, json: { detail: "Not mocked" } }),
      );
      await page.route("**/api/auth/config", (route) =>
        route.fulfill({
          json: {
            auth_mode: "password",
            oidc_enabled: false,
            display_name: "Sign in with SSO",
            auto_login: false,
          },
        }),
      );
      await page.route("**/api/auth/me", (route) => route.fulfill({ json: { authenticated } }));
      await page.route("**/api/auth/login", (route) => {
        authenticated = true;
        return route.fulfill({ json: { authenticated: true } });
      });
      await page.route("**/api/auth/logout", (route) => {
        authenticated = false;
        return route.fulfill({ json: { status: "ok", redirect_url: "/login?autologin=0" } });
      });
      await page.route("**/api/library/items{,?*}", (route) => {
        const movies = new URL(route.request().url()).searchParams.get("media_type") === "movie";
        return route.fulfill({
          json: {
            items: [
              movies
                ? mediaSummary({ id: 1, title: "Alien", media_type: "movie", year: 1979 })
                : mediaSummary({ id: 2, title: "Twin Peaks", media_type: "show", year: 1990 }),
            ],
            total: 1,
          },
        });
      });
      // A reload empties the query cache, so the open item is fetched on its own.
      await page.route(/\/api\/library\/items\/\d+$/, (route) => {
        const id = Number(new URL(route.request().url()).pathname.split("/").pop());
        return route.fulfill({
          json:
            id === 2
              ? mediaItem({ id: 2, title: "Twin Peaks", media_type: "show", year: 1990 })
              : mediaItem({
                  id,
                  title: id === 1 ? "Alien" : `Item ${id}`,
                  media_type: "movie",
                  year: 1979,
                }),
        });
      });
      await page.route("**/api/settings", (route) =>
        route.fulfill({ json: appSettings({ workflow: "art", auto_match_art: false }) }),
      );
      await page.route("**/api/collections/defaults{,?*}", (route) => route.fulfill({ json: {} }));
      await page.route("**/api/collection-groups{,?*}", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/collection-groups/*", (route) => route.fulfill({ json: {} }));
      await page.route("**/api/collections/capabilities{,?*}", (route) =>
        route.fulfill({ json: collectionCapabilities() }),
      );
      await page.route("**/api/library/libraries{,?*}", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/bulk/assets/schedules", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/media-server/libraries", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/media-server/links", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/collections/field-values?*", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/sync/schedules", (route) => route.fulfill({ json: [] }));
      await page.route("**/api/library/items/*/art/*/sources**", (route) =>
        route.fulfill({ json: { current_url: null, sources: {} } }),
      );
      await page.route("**/api/catalog/status", (route) => route.fulfill({ json: catalogStatus }));
      await page.route("**/api/catalog/items/*/record", (route) =>
        route.fulfill({ json: { found: false } }),
      );
      await page.route("**/api/catalog/items/*/sources", (route) =>
        route.fulfill({ json: { found: false, item: null, seasons: [] } }),
      );
      await page.route("**/api/catalog/sync", (route) =>
        route.fulfill({ json: { status: "started" } }),
      );
      await page.route("**/api/realtime/snapshot", (route) =>
        route.fulfill({ json: realtimeSnapshot }),
      );
      await page.route("**/api/library/folder-roots", (route) =>
        route.fulfill({ json: { movies: [], shows: [] } satisfies FolderRootsResponse }),
      );
      await page.route("**/api/job-snapshots/log/*", (route) => {
        const runId = new URL(route.request().url()).pathname.split("/").at(-1) ?? "";
        return route.fulfill({
          json: { items: [], offset: 0, run_id: runId, total: 0 } satisfies JobLogPage,
        });
      });
      await page.route("**/api/themes/search?**", (route) =>
        route.fulfill({ json: { results: [] } satisfies ThemeSearchResponse }),
      );
      // The collection editor reads these. A live-data resync refetches every
      // active query, so a 404 here reports "Live updates failed" over the page.
      await page.route("**/api/collections/presets{,?*}", (route) =>
        route.fulfill({
          json: { error: null, generated_at: null, presets: [] } satisfies PresetGallery,
        }),
      );
      await page.route("**/api/collections/presets/uses{,?*}", (route) =>
        route.fulfill({ json: { error: null, uses: [] } satisfies PresetUses }),
      );
      await page.route("**/api/collections/presets/issue{,?*}", (route) =>
        route.fulfill({
          json: { notes: [], reason: null, url: null } satisfies ContributionIssue,
        }),
      );
      await page.route("**/api/library/filters/saved{,?*}", (route) =>
        route.fulfill({ json: [] satisfies SavedFilterRead[] }),
      );
      await use();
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
    new RegExp(`${expectedPath.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:\\?[^#]*)?$`),
  );
  expect(new URL(page.url()).pathname).toBe(expectedPath);
  expect(new URL(page.url()).hash).toBe("");
}
