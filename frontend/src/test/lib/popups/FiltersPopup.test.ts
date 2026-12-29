import { storeCatalogStatus } from "../../helpers/catalog";
import { fireEvent, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  listCatalogEntriesOptions,
  listCollectionsOptions,
  listItemsOptions,
  listSavedFiltersOptions,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import FiltersPopup from "../../../lib/popups/FiltersPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { navigate, openSidebarGroup } from "../../../lib/router/routes";
import { uiState } from "../../../lib/stores/uiState.svelte";
import {
  mockFetch,
  mockFetchRoutes,
  mockFetchSequence,
  heldRoute,
  mockOutage,
  sent,
} from "../../helpers/fetch";
import {
  appSettings,
  catalogRow,
  collection,
  collectionCapabilities,
  mediaSummary as mediaItem,
  catalogStatus,
} from "../../helpers/fixtures";
import { answerConfirmation } from "../../helpers/notifications";
import { chooseOption, renderWithQueryClient, retryEach } from "../../helpers/render";
import { ART_SOURCES, THEME_SOURCES } from "../../../lib/utils/sidebar/sidebarFilters";
import { filterState, defaultFilters } from "../../../lib/stores/filterState.svelte";

/** Hold *items* as the library's movies. */
function storeMovies(...items: ReturnType<typeof mediaItem>[]) {
  queryClient.setQueryData(listItemsOptions({ query: { media_type: "movie" } }).queryKey, {
    items,
  });
}

// sidebarTab/sidebarMode are derived from the URL, so the route sets them.
describe("FiltersPopup edits one draft of the filter set", () => {
  beforeEach(async () => {
    await navigate("/movies", { replace: true });
    queryClient.clear();
    // No saved custom filters, without asking.
    queryClient.setQueryData(listSavedFiltersOptions().queryKey, []);
    mockFetch([]);
    filterState.set(defaultFilters());
    uiState.searchQuery = "";
    uiState.searchField = "title";
    storeCatalogStatus(catalogStatus({ enabled: false }));
    queryClient.setQueryData(listItemsOptions({ query: { media_type: "show" } }).queryKey, {
      items: [],
    });
  });

  it("offers an ID mismatch as a metadata issue while OvertureDB is enabled", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    const view = renderWithQueryClient(FiltersPopup);
    const issues = view.getByRole("region", { name: "Metadata issues" });
    await fireEvent.click(within(issues).getByRole("checkbox", { name: "ID mismatch" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));
    expect(filterState.movie.metadataIssues.flags).toEqual(["id_mismatch"]);
  });

  it("applies the draft to the active tab's filters", async () => {
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.click(view.getByRole("radio", { name: "Monitored" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.monitored).toBe("monitored");
    expect(filterState.show.monitored).toBe("all");
  });

  it("clears back to the shared defaults rather than a second copy of them", async () => {
    filterState.set({ ...defaultFilters(), themeLength: { min: 30, max: 400 } });

    const view = renderWithQueryClient(FiltersPopup);
    await fireEvent.click(view.getByRole("button", { name: "Reset filters" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie).toEqual(defaultFilters());
  });

  it("applies theme length and resolution ranges, leaving empty limits open", async () => {
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.input(view.getByLabelText("Min length (s)"), { target: { value: "30" } });
    await fireEvent.input(view.getByLabelText("Max length (s)"), { target: { value: "90" } });
    await fireEvent.click(
      within(view.getByRole("radiogroup", { name: "Resolution art type" })).getByRole("radio", {
        name: "Background",
      }),
    );
    await fireEvent.input(view.getByLabelText("Max width (px)"), { target: { value: "1280" } });
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.themeLength).toEqual({ min: 30, max: 90 });
    expect(filterState.movie.resolution).toEqual({
      artType: "background",
      min: null,
      max: 1280,
    });
  });

  it("applies selected theme sources", async () => {
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.click(view.getByRole("checkbox", { name: "File ID tag" }));
    await fireEvent.click(view.getByRole("checkbox", { name: "Downloaded" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.themeSources).toEqual(["download", "embedded_id"]);
  });

  it("applies selected art sources for the chosen artwork", async () => {
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.click(
      within(view.getByRole("radiogroup", { name: "Art source art type" })).getByRole("radio", {
        name: "Poster",
      }),
    );
    await fireEvent.click(view.getByRole("checkbox", { name: "TPDb" }));
    await fireEvent.click(view.getByRole("checkbox", { name: "TMDB" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.artSource).toEqual({
      artType: "poster",
      // Sources keep the list's alphabetical order.
      sources: ["tmdb", "tpdb"],
    });
    expect(view.queryByRole("checkbox", { name: "OvertureDB" })).toBeNull();
  });

  it("offers the TVDB ID metadata filter for shows only", async () => {
    const movieView = renderWithQueryClient(FiltersPopup);
    expect(movieView.getByRole("checkbox", { name: "No TMDB ID" })).toBeInTheDocument();
    expect(movieView.queryByRole("checkbox", { name: "No TVDB ID" })).toBeNull();
    movieView.unmount();

    await navigate("/shows", { replace: true });
    const showView = renderWithQueryClient(FiltersPopup);
    expect(showView.getByRole("checkbox", { name: "No TVDB ID" })).toBeInTheDocument();
  });

  it("drops selections for libraries that no longer exist when applying", async () => {
    mockFetch([
      { id: "lib-1", title: "Films", count: 3 },
      { id: "lib-2", title: "Kids", count: 1 },
    ]);
    filterState.set({ ...defaultFilters(), libraryIds: ["gone", "lib-1"] });
    const view = renderWithQueryClient(FiltersPopup);

    expect(await view.findByText("1 of 2 selected")).toBeInTheDocument();
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.libraryIds).toEqual(["lib-1"]);
  });

  it("leaves the stored filters untouched until Apply", async () => {
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.click(view.getByRole("radio", { name: "Unmonitored" }));

    expect(filterState.movie.monitored).toBe("all");
  });

  it("applies the media server and themerrdb filter drafts when active", async () => {
    storeCatalogStatus(catalogStatus());
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.click(view.getByRole("radio", { name: "Missing" }));
    await fireEvent.click(
      within(view.getByRole("radiogroup", { name: "ThemerrDB" })).getByRole("radio", {
        name: "Complete",
      }),
    );
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.mediaServer).toBe("missing");
    expect(filterState.movie.themerrDb).toBe("complete");
  });

  it.each([
    ["Unmonitor", true, "Monitor 0"],
    ["Monitor", false, "Unmonitor 0"],
  ])(
    "%ss the titles shown once that is confirmed, and says so meanwhile",
    async (operation, monitored, nothingToDo) => {
      storeMovies(mediaItem({ id: 1, monitored }), mediaItem({ id: 2, monitored }));
      const held = heldRoute();
      const { calls } = mockFetchRoutes({ "/api/library/items": held.route });
      const view = renderWithQueryClient(FiltersPopup);
      expect(view.getByRole("button", { name: nothingToDo })).toBeDisabled();
      const button = view.getByRole("button", { name: `${operation} 2` });
      await fireEvent.click(button);
      await answerConfirmation(false);
      expect(sent(calls, "PATCH")).toBeUndefined();

      await fireEvent.click(button);
      expect((await answerConfirmation(true)).title).toBe(`${operation} 2 filtered movies?`);
      expect(await view.findByText(`${operation}ing 2 movies...`)).toBeInTheDocument();
      held.answer({ item_ids: [1, 2], monitored: !monitored });
      expect(await view.findByText(`${operation}ed 2 movies.`)).toBeInTheDocument();
      expect(sent(calls, "PATCH")).toEqual({ item_ids: [1, 2], monitored: !monitored });
    },
  );

  it("counts operations using draft filters and the active search field", async () => {
    storeMovies(
      mediaItem({ id: 1, directors: ["Alice"], assets: { theme: { youtube_id: "theme" } } }),
      mediaItem({ id: 2, directors: ["Alice"], monitored: false }),
      mediaItem({
        id: 3,
        title: "Alice",
        directors: ["Bob"],
        assets: { theme: { youtube_id: "other" } },
      }),
    );
    uiState.searchQuery = "Alice";
    uiState.searchField = "director";
    const view = renderWithQueryClient(FiltersPopup);

    expect(view.getByRole("region", { name: "Bulk operations" })).toBeInTheDocument();
    expect(view.getByRole("button", { name: "Monitor 1" })).toBeEnabled();
    expect(view.getByRole("button", { name: "Unmonitor 1" })).toBeEnabled();
    expect(view.getByRole("button", { name: "Remove themes 2" })).toBeEnabled();
    expect(view.getByRole("button", { name: "Remove art 2" })).toBeEnabled();
    expect(view.getByRole("button", { name: "Delete from Overture 2" })).toBeEnabled();

    await fireEvent.click(view.getByRole("radio", { name: "Unmonitored" }));
    expect(view.getByRole("button", { name: "Remove themes 1" })).toBeEnabled();
    expect(view.getByRole("button", { name: "Delete from Overture 1" })).toBeEnabled();
    expect(filterState.movie.monitored).toBe("all");
  });

  it.each([
    ["art", "Remove art 2", "Delete the local image files"],
    ["theme", "Remove themes 2", "Delete the local MP3 files"],
  ])(
    "removes %s as chosen in one request for a fixed filtered target set",
    async (asset, label, deleteFiles) => {
      const items = [1, 2].map((id) =>
        mediaItem({
          id,
          title: `Item ${id}`,
          assets: { theme: { youtube_id: "theme", status: "complete" } },
        }),
      );
      storeMovies(...items, mediaItem({ id: 3 }));
      filterState.set({ ...defaultFilters(), theme: "complete" });
      const { calls } = mockFetchSequence([
        { body: [] }, // Libraries query on mount.
        {
          body: {
            forget: { count: 2 },
            delete_file: { count: 1 },
            delete_from_server: { count: 0, unavailable: "The media server has no copy" },
          },
        },
        { body: { ids: [1, 2], errors: {} } },
      ]);
      const view = renderWithQueryClient(FiltersPopup);
      await waitFor(() => expect(calls).toHaveLength(1));
      await fireEvent.click(view.getByRole("button", { name: label }));
      const dialog = await view.findByRole("dialog", { name: /^Remove the/ });
      // What cannot apply is shown, with why, and cannot be ticked.
      expect(
        within(dialog).getByRole("checkbox", { name: "Delete from the media server" }),
      ).toBeDisabled();
      expect(within(dialog).getByText("The media server has no copy")).toBeInTheDocument();
      expect(within(dialog).getByRole("checkbox", { name: "Forget the selection" })).toBeChecked();
      await answerConfirmation(true, undefined, [deleteFiles]);

      await waitFor(() =>
        expect(view.getByRole("status")).toHaveTextContent(
          "of 2 filtered movies: forgot the selection and deleted the local files.",
        ),
      );
      expect(calls[1]?.url).toBe("/api/assets/removal-options");
      expect(JSON.parse(calls[1]?.init.body as string)).toEqual({ asset, item_ids: [1, 2] });
      expect(calls[2]?.url).toBe("/api/assets/removal");
      expect(calls[2]?.init.method).toBe("POST");
      expect(JSON.parse(calls[2]?.init.body as string)).toEqual({
        target: { asset, item_ids: [1, 2] },
        removal: { forget: true, delete_file: true, delete_from_server: false },
      });
    },
  );

  it("deletes only draft-filtered items", async () => {
    storeMovies(mediaItem({ id: 1 }), mediaItem({ id: 2, monitored: false }));
    const held = heldRoute();
    const { calls } = mockFetchRoutes({ "/api/library/items/removal": held.route });
    const view = renderWithQueryClient(FiltersPopup);
    await fireEvent.click(view.getByRole("radio", { name: "Unmonitored" }));
    await fireEvent.click(view.getByRole("button", { name: "Delete from Overture 1" }));
    expect((await answerConfirmation(true)).title).toBe("Delete 1 filtered movie?");

    expect(await view.findByText("Deleting 1 movie...")).toBeInTheDocument();
    held.answer({ item_ids: [2] });
    expect(await view.findByText("Deleted 1 movie from Overture.")).toBeInTheDocument();
    expect(sent(calls, "/removal")).toEqual({ item_ids: [2] });
  });

  it.each(["Remove art 1", "Remove themes 1", "Delete from Overture 1"])(
    "does not run %s when confirmation is cancelled",
    async (label) => {
      storeMovies(mediaItem({ assets: { theme: { youtube_id: "theme" } } }));
      const { calls } = mockFetchRoutes({
        "/api/library/libraries": [],
        "/api/assets/removal-options": {
          forget: { count: 1 },
          delete_file: { count: 0 },
          delete_from_server: { count: 1 },
        },
      });
      const view = renderWithQueryClient(FiltersPopup);
      await fireEvent.click(view.getByRole("button", { name: label }));
      await answerConfirmation(false);
      expect(
        calls.some(({ url, init }) => init.method === "POST" && !url.endsWith("/removal-options")),
      ).toBe(false);
    },
  );

  it("keeps the complete target set in cache when a bulk request fails", async () => {
    queryClient.setQueryData(listItemsOptions({ query: { media_type: "movie" } }).queryKey, {
      items: [1, 2, 3].map((id) => mediaItem({ id, title: `Item ${id}` })),
    });
    const { calls } = mockFetchSequence([
      { body: [] },
      { body: { detail: "Delete failed" }, init: { status: 500 } },
    ]);
    const view = renderWithQueryClient(FiltersPopup);
    await waitFor(() => expect(calls).toHaveLength(1));
    await fireEvent.click(view.getByRole("button", { name: "Delete from Overture 3" }));
    await answerConfirmation(true);

    await waitFor(() => expect(view.getByRole("alert")).toHaveTextContent("Delete failed"));
    expect(calls.filter((call) => call.init.method === "POST")).toHaveLength(1);
    expect(view.getByRole("button", { name: "Delete from Overture 3" })).toBeEnabled();
  });
  it.each([
    ["set_group", { collection_group: "Weekend" }],
    ["set_order", { order_type: "title.asc" }],
    // Inheriting the group's or global default is the first choice.
    ["set_order", { order_type: null }],
    ["apply_sort_title_format", { sort_title_format: "+{title}" }],
    ["set_visibility", { collection_mode: "hide", visible_home: true }],
    ["orphan", {}],
    ["delete", { delete_target: "server" }],
  ])("applies %s only to filtered collections in the open group", async (operation, expected) => {
    await navigate("/collections");
    openSidebarGroup("Weekend");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({
        id: 1,
        title: "Empty",
        collection_group: "Weekend",
        child_count: 0,
        below_minimum: true,
      }),
      collection({
        id: 2,
        title: "Other group",
        collection_group: "Other",
        child_count: 0,
        below_minimum: true,
      }),
      collection({
        id: 3,
        title: "Populated",
        collection_group: "Weekend",
        child_count: 2,
        below_minimum: false,
      }),
    ]);
    const { calls } = mockFetchRoutes({
      "/api/library/libraries": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collections/bulk-operation": { collection_ids: [1], errors: {} },
      "/api/collection-groups": [
        { name: "Ungrouped", set: null },
        { name: "Weekend", set: null },
      ],
    });
    const view = renderWithQueryClient(FiltersPopup);
    // Plex offers smart collections, so the server's options have loaded.
    await view.findByRole("radiogroup", { name: "Kind" });
    await fireEvent.click(
      within(view.getByRole("radiogroup", { name: "Size" })).getByLabelText("Empty"),
    );
    const operationLabels = {
      set_group: "Assign group",
      set_order: "Set sort",
      apply_sort_title_format: "Format sort titles",
      set_visibility: "Set visibility",
      orphan: "Orphan managed",
      delete: "Delete collections",
    } as const;
    await chooseOption(
      view.getByLabelText("Operation"),
      operationLabels[operation as keyof typeof operationLabels],
    );
    if (operation === "set_group") {
      await chooseOption(view.getByLabelText("Target group"), "Weekend");
    } else if (operation === "set_order" && "order_type" in expected && expected.order_type) {
      await chooseOption(await view.findByLabelText(/^Sort/), "Title (A to Z)");
    } else if (operation === "apply_sort_title_format") {
      await fireEvent.input(view.getByRole("textbox", { name: /^Sort title template/ }), {
        target: { value: "+{title}" },
      });
    } else if (operation === "set_visibility") {
      await chooseOption(view.getByLabelText("Visibility"), "Hide collection");
      await fireEvent.click(view.getByLabelText("Visible on home"));
    }
    await fireEvent.click(view.getByRole("button", { name: "Apply to 1 collection" }));
    await answerConfirmation(true, operation === "delete" ? "From Plex only" : undefined);
    await waitFor(() => expect(calls.some((call) => call.init.method === "POST")).toBe(true));
    expect(sent(calls, "POST")).toEqual({ collection_ids: [1], operation, ...expected });
  });

  it("exports the collections the filters match as a file", async () => {
    const createObjectURL = vi.fn(() => "blob:file");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    await navigate("/collections");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, title: "Saga" }),
      collection({ id: 2, title: "Epic" }),
    ]);
    const { calls } = mockFetchRoutes({
      "/api/library/libraries": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collection-groups": [{ name: "Ungrouped", set: null }],
      "/api/collections/presets/export": {
        text: '{"preset_version": 1, "collections": []}',
        count: 2,
        refused: [],
        warnings: [],
        issue: null,
      },
    });
    const view = renderWithQueryClient(FiltersPopup);
    await view.findByRole("radiogroup", { name: "Kind" });
    await chooseOption(view.getByLabelText("Operation"), "Export as a file");
    await fireEvent.click(view.getByRole("button", { name: "Apply to 2 collections" }));
    await waitFor(() => expect(createObjectURL).toHaveBeenCalledOnce());
    // Matches go by title: Epic, then Saga.
    expect(sent(calls, "/api/collections/presets/export")).toEqual({ collection_ids: [2, 1] });
    vi.unstubAllGlobals();
  });

  it("lists collection operations and target groups alphabetically, without group actions", async () => {
    await navigate("/collections");
    openSidebarGroup("Weekend");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, title: "Saga", collection_group: "Weekend" }),
    ]);
    mockFetchRoutes({
      "/api/library/libraries": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collection-groups": [
        { name: "Weekend", set: null },
        { name: "Anime", set: null },
        { name: "Ungrouped", set: null },
      ],
    });
    const view = renderWithQueryClient(FiltersPopup);
    await view.findByRole("radiogroup", { name: "Kind" });
    await fireEvent.click(view.getByLabelText("Operation"));
    const listbox = view.getByRole("listbox");
    // Offered once a server is known to take it.
    await within(listbox).findByRole("option", { name: "Set visibility" });
    const operations = within(listbox)
      .getAllByRole("option")
      .map((option) => option.textContent.trim());
    expect(operations).toEqual([
      "Adopt unmanaged",
      "Assign group",
      "Delete collections",
      "Export as a file",
      "Format sort titles",
      "Orphan managed",
      "Set sort",
      "Set visibility",
    ]);
    await fireEvent.click(view.getByRole("option", { name: "Assign group" }));
    await fireEvent.click(view.getByLabelText("Target group"));
    await waitFor(() =>
      expect(
        within(view.getByRole("listbox"))
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["Anime", "Ungrouped", "Weekend"]),
    );
    await fireEvent.keyDown(view.getByLabelText("Target group"), { key: "Escape" });
    // Groups are renamed and deleted on their own page, not among the filters.
    expect(view.queryByRole("button", { name: /rename/i })).toBeNull();
    expect(view.queryByRole("button", { name: /delete group/i })).toBeNull();
  });

  it("groups collection filters: status first, then art, theme, metadata, bulk and collection operations", async () => {
    await navigate("/collections");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, []);
    mockFetchRoutes({
      "/api/library/libraries": [],
      "/api/collections/capabilities": collectionCapabilities(),
    });
    const view = renderWithQueryClient(FiltersPopup);
    await view.findByRole("radiogroup", { name: "Kind" });

    for (const name of [
      "Status",
      "Art",
      "Theme music",
      "Metadata issues",
      "Bulk operations",
      "Collection operations",
    ]) {
      expect(view.getByRole("button", { name, expanded: true })).toBeInTheDocument();
    }
    const status = within(view.getByRole("region", { name: "Status" }));
    // The most used first, and filters with the same choices side by side.
    expect(
      status.getAllByRole("radiogroup").map((group) => group.getAttribute("aria-label")),
    ).toEqual([
      "Monitor status",
      "Art complete",
      "Theme complete",
      "Aspect ratio",
      "Media server",
      "Last sync",
      "Size",
      "Management",
      "Kind",
      "Made as",
      "Holds",
    ]);
    expect(
      within(view.getByRole("region", { name: "Art" })).getByRole("group", {
        name: "Art resolution",
      }),
    ).toBeInTheDocument();
    expect(view.queryByRole("region", { name: "Collections" })).toBeNull();
    expect(view.queryByRole("region", { name: "Theme source" })).toBeNull();
  });

  it("narrows items to one collection holding the tab's media type", async () => {
    await navigate("/movies");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 6, title: "Lost", media_types: ["show"] }),
      collection({ id: 5, title: "Alien", media_types: ["movie"] }),
    ]);
    mockFetchRoutes({ "/api/library/libraries": [] });
    const view = renderWithQueryClient(FiltersPopup);

    const select = await view.findByRole("combobox", { name: "Collection" });
    await fireEvent.click(select);
    expect(view.queryByRole("option", { name: "Lost" })).toBeNull();
    await fireEvent.click(view.getByRole("option", { name: "Alien" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.collectionId).toBe(5);
  });

  it("discards the drafts of the catalog entries the filters match", async () => {
    await navigate("/overturedb/movies");
    storeCatalogStatus(catalogStatus({ enabled: true }));
    queryClient.setQueryData(
      listCatalogEntriesOptions({ query: { media_type: "movie" } }).queryKey,
      [
        catalogRow({ entry_key: "tmdb-1", title: "Drafted", has_draft: true }),
        catalogRow({ entry_key: "tmdb-2", title: "Clean" }),
      ],
    );
    const { calls } = mockFetchRoutes({
      "/api/catalog/catalog/movie/drafts": { discarded: 1 },
    });
    const view = renderWithQueryClient(FiltersPopup);

    await fireEvent.click(view.getByRole("button", { name: "Discard drafts (1)" }));
    await answerConfirmation(true);

    await waitFor(() =>
      expect(calls.find((call) => call.init.method === "DELETE")?.init.body).toBe(
        JSON.stringify({ entry_keys: ["tmdb-1"] }),
      ),
    );
  });

  it("removes the themes of the matching collections as chosen", async () => {
    await navigate("/collections");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, assets: { theme: { youtube_id: "abcdefghijk" } } }),
      collection({ id: 2 }),
    ]);
    const { calls } = mockFetchRoutes({
      "/api/library/libraries": [],
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/assets/removal": { ids: [1], errors: {} },
      "/api/assets/removal-options": {
        forget: { count: 1 },
        delete_file: { count: 0, unavailable: "Plex keeps collection themes itself" },
        delete_from_server: { count: 1 },
      },
    });
    const view = renderWithQueryClient(FiltersPopup);
    await fireEvent.click(await view.findByRole("button", { name: /Remove themes 2/ }));
    await answerConfirmation(true, undefined, ["Delete from the media server"]);
    await waitFor(() =>
      expect(sent(calls, "/assets/removal")).toEqual({
        target: { asset: "theme", collection_ids: [1, 2] },
        removal: { forget: true, delete_file: false, delete_from_server: true },
      }),
    );
    expect(sent(calls, "/removal-options")).toEqual({ asset: "theme", collection_ids: [1, 2] });
  });

  it("monitors, adopts and deletes collections only once confirmed", async () => {
    await navigate("/collections");
    settingsState.load(appSettings());
    queryClient.setQueryData(listCollectionsOptions().queryKey, [
      collection({ id: 1, title: "Saga", monitored: true, collection_group: "Weekend" }),
      collection({ id: 2, title: "Imported", managed: false, monitored: true }),
    ]);
    const held = heldRoute();
    const removal = heldRoute();
    let answer: () => Response | Promise<Response> = held.route;
    const { calls } = mockFetchRoutes({
      "/api/library/libraries": [],
      "/api/collections/capabilities": collectionCapabilities({ server_types: ["jellyfin"] }),
      "/api/collection-groups": [{ name: "Weekend", set: null }],
      "/api/collections/bulk-operation": async () => answer(),
      "/api/assets/removal": removal.route,
      "/api/assets/removal-options": {
        forget: { count: 1 },
        delete_file: { count: 0 },
        delete_from_server: { count: 0 },
      },
    });
    const bodies = () =>
      calls
        .filter((call) => call.url.endsWith("/bulk-operation"))
        .map((call) => JSON.parse(String(call.init.body)) as Record<string, unknown>);
    const view = renderWithQueryClient(FiltersPopup);
    await fireEvent.click(await view.findByRole("button", { name: "Unmonitor 1" }));
    await answerConfirmation(true);
    expect(await view.findByText("Updating 1 collection...")).toBeInTheDocument();
    held.answer({ collection_ids: [1], errors: {} });
    expect(await view.findByText("Unmonitored 1 collection.")).toBeInTheDocument();
    expect(bodies()).toEqual([
      { collection_ids: [1], operation: "set_monitored", monitored: false },
    ]);
    answer = () => Response.json({ collection_ids: [1], errors: {} });

    await fireEvent.click(view.getByRole("button", { name: /^Remove art / }));
    await answerConfirmation(true);
    expect(await view.findByText("Removing...")).toBeInTheDocument();
    removal.answer({ ids: [1], errors: {} });

    const operation = view.getByLabelText("Operation");
    await waitFor(() => expect(operation).toBeEnabled());
    await chooseOption(operation, "Adopt unmanaged");
    await fireEvent.input(view.getByLabelText("Target group"), { target: { value: "Imports" } });
    const apply = view.getByRole("button", { name: "Apply to 1 collection" });
    await fireEvent.click(apply);
    await answerConfirmation(false);
    expect(bodies()).toHaveLength(1);
    await fireEvent.click(apply);
    await answerConfirmation(true);
    await waitFor(() =>
      expect(bodies().at(-1)).toEqual({
        collection_ids: [2],
        operation: "adopt",
        collection_group: "Imports",
      }),
    );

    await waitFor(() => expect(operation).toBeEnabled());
    await chooseOption(operation, "Delete collections");
    await fireEvent.click(view.getByRole("button", { name: "Apply to 1 collection" }));
    await answerConfirmation(false);
    expect(bodies()).toHaveLength(2);
    await chooseOption(operation, "Set sort");
    expect(view.queryByText("Smart collections cannot use a custom order.")).toBeNull();
  });

  it("offers collection operations by what could be read, and reads the groups again", async () => {
    await navigate("/collections");
    settingsState.load(appSettings());
    const outage = mockOutage({ "/api/collection-groups": [], "/api/collections": [] });
    const view = renderWithQueryClient(FiltersPopup);
    expect(await view.findByRole("button", { name: "Apply to 0 collections" })).toBeDisabled();
    await view.findAllByRole("button", { name: "Retry collection groups" });
    outage.restore();
    await retryEach("collection groups");
    queryClient.setQueryData(listCollectionsOptions().queryKey, [collection({ id: 1 })]);
    const operation = view.getByLabelText("Operation");
    await waitFor(() => expect(operation).toBeEnabled());
    await chooseOption(operation, "Set sort");
    await fireEvent.click(view.getByLabelText("Sort"));
    expect(
      within(view.getByRole("listbox"))
        .getAllByRole("option")
        .map((option) => option.textContent.trim()),
    ).toEqual(["Inherit group or global default"]);
  });

  it("chooses every option of a list at once, and bounds the width from below", async () => {
    const view = renderWithQueryClient(FiltersPopup);
    for (const name of [/all sources$/, /all theme source$/, /all issues$/i]) {
      await fireEvent.click(view.getByRole("checkbox", { name }));
    }
    await fireEvent.click(view.getByRole("radio", { name: "Any selected" }));
    await fireEvent.input(view.getByLabelText("Min width (px)"), { target: { value: "640" } });
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.artSource.sources).toEqual(ART_SOURCES);
    expect(filterState.movie.themeSources).toEqual(THEME_SOURCES);
    expect(filterState.movie.metadataIssues.mode).toBe("any");
    expect(filterState.movie.metadataIssues.flags).toContain("no_tmdb_id");
    expect(filterState.movie.resolution.min).toBe(640);
  });

  it("chooses libraries one by one or all, and a saved filter", async () => {
    mockFetchRoutes({
      "/api/library/libraries": [
        { id: "lib-1", title: "Films", count: 3, server_id: 1 },
        { id: "lib-2", title: "Kids", count: 1, server_id: 1 },
      ],
    });
    queryClient.setQueryData(listSavedFiltersOptions().queryKey, [
      {
        id: 5,
        name: "Old films",
        media_type: "movie",
        media_types: ["movie"],
        criteria: { mode: "all", conditions: [], groups: [] },
      } as never,
    ]);
    const view = renderWithQueryClient(FiltersPopup);
    expect(await view.findByText("All libraries")).toBeInTheDocument();
    await fireEvent.click(view.getByRole("checkbox", { name: "Select all libraries" }));
    expect(view.getByText("2 of 2 selected")).toBeInTheDocument();
    await fireEvent.click(view.getByRole("checkbox", { name: /^Kids/ }));
    expect(view.getByText("1 of 2 selected")).toBeInTheDocument();
    await chooseOption(view.getByRole("combobox", { name: "Saved filter" }), "Old films");
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));

    expect(filterState.movie.libraryIds).toEqual(["lib-1"]);
    expect(filterState.movie.customFilter).toBe(5);
  });

  it("filters TMDB results by what is held, and keeps them when closed", async () => {
    uiState.openPopupByName("filters");
    uiState.searchField = "tmdb";
    const view = renderWithQueryClient(FiltersPopup);
    const library = within(view.getByRole("radiogroup", { name: "In library" }));
    await fireEvent.click(library.getByRole("radio", { name: "Missing" }));
    await fireEvent.click(view.getByRole("button", { name: "Cancel" }));
    expect(uiState.openPopup).toBeNull();
    expect(filterState.tmdb.inLibrary).toBe("all");

    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));
    expect(filterState.tmdb.inLibrary).toBe("missing");

    uiState.openPopupByName("filters");
    await fireEvent.click(view.getByRole("button", { name: "Close popup" }));
    expect(uiState.openPopup).toBeNull();
    filterState.tmdb = defaultFilters();
  });

  it("chooses the poster style the catalog's collections are listed by", async () => {
    storeCatalogStatus(catalogStatus({ enabled: true }));
    await navigate("/overturedb/collections");
    mockFetchRoutes({});
    const view = renderWithQueryClient(FiltersPopup);
    const styles = within(view.getByRole("radiogroup", { name: "Poster style" }));
    await fireEvent.click(styles.getByRole("radio", { name: "Matte" }));
    await fireEvent.click(view.getByRole("button", { name: "Apply filters" }));
    expect(uiState.catalogPosters).toBe("matte");
    uiState.setCatalogPosters("individual");
  });
});
