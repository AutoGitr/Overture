import { uiState } from "../../../lib/stores/uiState.svelte";
import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { getItemOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import type { DatabaseRecord, MediaItemRead } from "../../../generated/rest/types.gen";
import DbRecordPopup from "../../../lib/popups/DbRecordPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { goToCatalogEntry, goToItem, navigate, route } from "../../../lib/router/routes";
import { mockFetchRoutes } from "../../helpers/fetch";
import { catalogDetail, catalogEntry, mediaItem } from "../../helpers/fixtures";
import { renderWithQueryClient } from "../../helpers/render";

const alien = mediaItem({ id: 7, title: "Alien", tmdb_id: 348 });
const alienRecord: DatabaseRecord = {
  stored: [
    {
      table: "media_items",
      title: "media_items 7",
      values: { id: 7, title: "Alien", tmdb_id: 348 },
    },
    {
      table: "seasons",
      title: "Season 1",
      values: { id: 3, media_item_id: 7, season_num: 1 },
    },
  ],
  values: { genre: ["Horror", "Sci-Fi"] },
  derived: { art_status: "missing" },
  catalog: null,
};

function stubClipboard(writeText?: (value: string) => Promise<void>) {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: writeText ? { writeText } : undefined,
  });
}

/** The copy button of a field, named by its key and value. */
function field(name: string) {
  return screen.getByRole("button", { name: new RegExp(`^${name} `) });
}

/** Open *item*'s detail route, with its record cached as the detail view left it. */
async function openItem(item: MediaItemRead) {
  queryClient.setQueryData(getItemOptions({ path: { item_id: item.id } }).queryKey, item);
  await goToItem(item);
  expect(route.params.itemSlug).toMatch(new RegExp(`^${item.id}-`));
}

async function renderPopup() {
  const view = renderWithQueryClient(DbRecordPopup);
  await screen.findByRole("dialog", { name: /^Database record/ });
  return view;
}

describe("DbRecordPopup", () => {
  beforeEach(async () => {
    queryClient.clear();
    await openItem(alien);
  });

  it("groups what the database stores apart from what the API derives", async () => {
    const { calls } = mockFetchRoutes({
      "/api/library/items/7/record": alienRecord,
    });

    await renderPopup();

    expect(
      await screen.findByRole("heading", { name: "Stored in media_items" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Database record - Alien" })).toBeVisible();
    expect(field("title")).toHaveTextContent("Alien");
    expect(screen.getByRole("button", { name: "Season 1", expanded: false })).toBeInTheDocument();
    await fireEvent.click(
      screen.getByRole("button", { name: "Values, such as genres and people", expanded: false }),
    );
    expect(screen.getByText('["Horror","Sci-Fi"]')).toBeVisible();
    expect(screen.getByRole("heading", { name: "Derived by the API" })).toBeInTheDocument();
    expect(field("art_status")).toHaveTextContent("missing");
    expect(calls.map((call) => call.url)).toContain("/api/library/items/7/record");
    expect(screen.getByText("OvertureDB has no entry for this.")).toBeInTheDocument();
  });

  it("copies a value and marks only the field copied last", async () => {
    mockFetchRoutes({
      "/api/library/items/7/record": alienRecord,
    });
    const writeText = vi.fn().mockResolvedValue(undefined);
    stubClipboard(writeText);
    await renderPopup();

    await fireEvent.click(await screen.findByRole("button", { name: /^title / }));
    await waitFor(() => expect(field("title").querySelector(".text-success")).not.toBeNull());
    await fireEvent.click(field("tmdb_id"));

    expect(writeText.mock.calls).toEqual([["Alien"], ["348"]]);
    await waitFor(() => expect(field("tmdb_id").querySelector(".text-success")).not.toBeNull());
    expect(field("title").querySelector(".text-success")).toBeNull();
  });

  it("asks for a manual copy when the clipboard is unavailable", async () => {
    mockFetchRoutes({
      "/api/library/items/7/record": alienRecord,
    });
    stubClipboard();
    await renderPopup();

    await fireEvent.click(await screen.findByRole("button", { name: /^title / }));

    expect(
      await screen.findByText(
        "Clipboard access is unavailable. Select and copy the value manually.",
      ),
    ).toBeInTheDocument();
  });

  it("reports a record that cannot be read, and retries it", async () => {
    let available = false;
    mockFetchRoutes({
      "/api/library/items/7/record": () =>
        available ? Response.json(alienRecord) : Response.json({ detail: "Down" }, { status: 404 }),
    });
    await renderPopup();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("database record: Down");

    available = true;
    await fireEvent.click(within(alert).getByRole("button", { name: "Retry database record" }));

    expect(await screen.findByRole("button", { name: /^title / })).toHaveTextContent("Alien");
  });

  it("shows the matching OvertureDB entry", async () => {
    mockFetchRoutes({
      "/api/library/items/7/record": {
        ...alienRecord,
        catalog: catalogEntry({ title: "Alien (OvertureDB)", tmdb_id: 348 }),
      },
    });

    await renderPopup();

    const entry = await screen.findByRole("heading", { name: "OvertureDB entry" });
    expect(entry.closest("section")).toHaveTextContent("Alien (OvertureDB)");
  });

  it("shows the selected collection, never an item", async () => {
    await navigate("/collections/:collectionSlug", {
      params: { collectionSlug: "12-action" },
    });
    const { calls } = mockFetchRoutes({
      "/api/collections/12/record": {
        stored: [
          {
            table: "media_collections",
            title: "media_collections 12",
            values: { id: 12, title: "Action" },
          },
        ],
        values: {},
        derived: {},
      },
    });

    await renderPopup();

    expect(
      await screen.findByRole("heading", { name: "Stored in media_collections" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("dialog", { name: "Database record - Action" })).toBeVisible();
    expect(calls.map((call) => call.url)).toEqual(["/api/collections/12/record"]);
  });

  it("shows a catalog entry beside its draft", async () => {
    goToCatalogEntry({ media_type: "movie", entry_key: "tmdb-348" });
    await waitFor(() => expect(route.params.entrySlug).toBe("tmdb-348"));
    mockFetchRoutes({
      "/api/catalog/catalog/movie/tmdb-348": catalogDetail({
        draft: catalogEntry({ poster_url: "https://image.test/draft.jpg" }),
      }),
    });

    await renderPopup();

    expect(await screen.findByRole("heading", { name: "OvertureDB entry" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: /^Stored in/ })).not.toBeInTheDocument();
    // A local draft is inspectable beside the synced entry.
    const draft = await screen.findByRole("heading", { name: "Local draft" });
    expect(draft.closest("section")).toHaveTextContent("https://image.test/draft.jpg");
  });

  it("marks a copied field only for a moment", async () => {
    mockFetchRoutes({
      "/api/library/items/7/record": alienRecord,
    });
    stubClipboard(vi.fn().mockResolvedValue(undefined));
    await renderPopup();
    const title = await screen.findByRole("button", { name: /^title / });
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    await fireEvent.click(title);
    await vi.waitFor(() => expect(title.querySelector(".text-success")).not.toBeNull());
    vi.advanceTimersByTime(1500);
    await vi.waitFor(() => expect(title.querySelector(".text-success")).toBeNull());
  });

  it.each(["Close popup", "Close"])("closes with %s", async (name) => {
    mockFetchRoutes({});
    uiState.openPopupByName("database");
    await renderPopup();
    await fireEvent.click(screen.getByRole("button", { name }));
    expect(uiState.openPopup).toBeNull();
  });
});
