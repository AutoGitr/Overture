import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import CollectionPage from "../../../../lib/router/pages/CollectionPage.svelte";
import { listCollectionsOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { queryClient } from "../../../../lib/rest/queryClient";
import { goToCollection, navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { syncSelection } from "../../../../lib/stores/syncSelection.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { heldRoute, mockFetchRoutes, sent } from "../../../helpers/fetch";
import {
  addedCollection,
  appSettings,
  collectionCapabilities,
  collectionDetail,
  collectionRule,
  mediaSummary,
  artCandidate,
  catalogStatus,
  mediaServers,
  withAsset,
} from "../../../helpers/fixtures";
import { answerConfirmation } from "../../../helpers/notifications";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

const members = [
  mediaSummary({ id: 1, title: "First", library_id: "movies", server_item_id: "m1" }),
  mediaSummary({ id: 2, title: "Second", library_id: "movies", server_item_id: "m2" }),
];
const third = mediaSummary({ id: 3, title: "Third", library_id: "other", server_item_id: "m3" });
// Append keeps members chosen by hand as well as what the criteria match.
const rule = collectionRule({ sync_mode: "append" });
const detail = collectionDetail({
  id: 12,
  title: "Saga",
  library_ids: ["movies"],
  member_ids: members.map((member) => member.id),
  child_count: 2,
  rule,
  effective_sync_mode: "append",
});
const movieLibrary = { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 2 };

/** Add a source condition to the criteria and fill in its one input. */
async function addSource(sourceLabel: string, input: string, value: string) {
  await fireEvent.click(await screen.findByRole("button", { name: "Condition" }));
  await chooseOption(screen.getByLabelText("Criteria condition 1 field"), sourceLabel);
  await fireEvent.change(screen.getByLabelText(input), { target: { value } });
}

async function addTmdbTitles() {
  return addSource("TMDB title list", "Criteria condition 1 TMDB IDs", "11");
}

/** Choose exactly one library in Setup's Libraries. */
async function onlyLibrary(scope: Pick<typeof screen, "getByRole">, name: string) {
  const libraries = within(scope.getByRole("group", { name: "Libraries" }));
  const chosen = libraries.getByRole("checkbox", { name });
  for (const box of libraries.getAllByRole<HTMLInputElement>("checkbox")) {
    if (box.checked !== (box === chosen)) await fireEvent.click(box);
  }
}

/** Open the collection's page, answering *routes* besides what every page reads. */
function open(routes: Record<string, unknown> = {}) {
  const api = mockFetchRoutes({
    "/api/collections/defaults": {},
    "/api/collections/capabilities": collectionCapabilities(),
    "/api/collection-groups": [],
    "/api/collections/12": detail,
    "/api/library/items": { items: members },
    "/api/library/libraries": [movieLibrary],
    ...routes,
  });
  return { ...api, ...renderWithQueryClient(CollectionPage) };
}

describe("collection management", () => {
  beforeEach(async () => {
    queryClient.clear();
    settingsState.load(appSettings());
    await navigate("/collections/:collectionSlug", {
      params: { collectionSlug: "12-saga" },
    });
  });

  it("identifies a retained collection that is absent from the media server", async () => {
    open({
      "/api/collections/12": { ...detail, withheld: true },
    });
    expect(await screen.findByText("Not on server")).toHaveAttribute(
      "title",
      "Saved in Overture only",
    );
  });

  it("removes members through the API and keeps the collection view in sync", async () => {
    const { calls } = open({
      "/api/collections/12/members": { ...detail, member_ids: [2], child_count: 1 },
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));
    await fireEvent.click(
      await screen.findByRole("button", { name: "Remove First from collection" }),
    );
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Remove First from collection" }),
      ).not.toBeInTheDocument(),
    );
    const put = calls.find((call) => call.init.method === "PUT");
    expect(put?.url).toBe("/api/collections/12/members");
    expect(put?.init.body).toBe(JSON.stringify({ member_ids: [2], order_type: "release.asc" }));
  });

  it("saves rule overrides, then syncs only from Operations", async () => {
    const { calls } = open({
      "/api/collections/12": { ...detail, rule },
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    await chooseOption(await screen.findByLabelText("Sync mode"), "Append");
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(calls.some((call) => call.init.method === "PUT")).toBe(true));
    const puts = calls.filter((call) => call.init.method === "PUT");
    expect(puts).toHaveLength(1);
    const { rule: saved } = JSON.parse(String(puts[0]?.init.body));
    expect(saved.sync_mode).toBe("append");
    expect(saved.minimum_items).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));
    await waitFor(() => expect(uiState.openPopup).toBe("operations"));
    expect(uiState.operationsTab).toBe("sync");
    expect(syncSelection.collections.ids).toEqual([12]);
    expect(syncSelection.libraries).toEqual([]);
    expect(calls.some((call) => call.url.includes("sync"))).toBe(false);
    uiState.closePopup();
  });

  it.each([
    ["an existing", "Weekend"],
    ["a typed", "Fresh"],
  ])("saves %s group name", async (_kind, name) => {
    const { calls } = open({
      "/api/collection-groups": [
        { name: "default-decades", set: null },
        { name: "Weekend", set: null },
      ],
    });
    const group = await screen.findByRole("combobox", { name: "Group" });
    await fireEvent.input(group, { target: { value: name } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(calls, "PUT")).toMatchObject({ collection_group: name }));
  });

  it("only offers manual additions for manual and append collections", async () => {
    open({
      "/api/collections/12": { ...detail, effective_sync_mode: "sync" },
    });
    await screen.findByRole("heading", { name: "Saga" });
    expect(screen.queryByLabelText("Add item")).toBeNull();
    const settings = within(await screen.findByRole("region", { name: "Collection settings" }));
    expect(settings.getByLabelText("Sort")).toBeInTheDocument();
  });

  it("supports keyboard mode navigation with each header group in a bar of its own", async () => {
    const { container } = open({
      "/api/collections/12/art/poster/sources": { sources: {}, current_url: null },
    });
    const configure = await screen.findByRole("tab", { name: "Configure" });
    await fireEvent.keyDown(configure, { key: "ArrowRight" });
    expect(await screen.findByRole("tab", { name: "Art", selected: true })).toHaveFocus();
    const rows = container.querySelectorAll(":scope .detail-sections > .detail-tab-row");
    expect(rows).toHaveLength(2);
    // A row wraps between its bars, so the record actions are a bar beside the modes.
    expect(screen.getByRole("group", { name: "Record actions" })).toHaveClass("tab-bar");
    expect(rows[0]?.contains(screen.getByRole("group", { name: "Record actions" }))).toBe(true);
    expect(rows[1]?.contains(screen.getByRole("tablist", { name: "Art categories" }))).toBe(true);
  });

  it("defaults a fresh draft to its only library and leaves multiple libraries unselected", async () => {
    await navigate("/collections/new");
    const view = open();
    await waitFor(() => expect(screen.getByRole("checkbox", { name: "Movies" })).toBeChecked());
    expect(screen.getByLabelText("Title")).toHaveValue("");
    view.unmount();
    queryClient.clear();
    await navigate("/collections/new");
    open({
      "/api/library/libraries": [movieLibrary, { ...movieLibrary, id: "other", title: "Other" }],
    });
    await screen.findByRole("checkbox", { name: "Other" });
    for (const name of ["Movies", "Other"]) {
      expect(screen.getByRole("checkbox", { name })).not.toBeChecked();
    }
  });

  it("edits an explicit TMDB ID without matching or automatic voting controls", async () => {
    const { calls } = open({
      "/api/collections/12": { ...detail, tmdb_collection_id: 10 },
    });
    const input = await screen.findByLabelText("Collection TMDB franchise ID");
    expect(input).toHaveValue("10");
    expect(screen.queryByRole("button", { name: "Reset to auto" })).toBeNull();
    await fireEvent.input(input, { target: { value: "99" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(sent(calls, "PUT")).toMatchObject({ tmdb_collection_id: 99 }));
  });

  it("shows collection artwork status, clears a selected slot, and offers generated art without an ID", async () => {
    const selected = {
      ...withAsset(detail, "poster", {
        url: "https://example.test/poster.jpg",
        source: "tmdb",
        status: "complete",
      }),
      art_status: "partial" as const,
    };
    goToCollection(detail, "poster");
    const { calls } = open({
      "/api/collections/12": selected,
      "/api/collections/12/art/poster/sources": {
        sources: {
          generated: [
            artCandidate({
              url: "/api/collections/12/art/poster/generated/dark",
              source: "generated",
              generated: "dark",
            }),
          ],
        },
        current_url: null,
      },
      "/api/collections/12/art/poster": { status: "ok" },
      "/api/assets/removal": { ids: [12], errors: {} },
      "/api/assets/removal-options": {
        forget: { count: 1 },
        delete_file: { count: 0, unavailable: "Overture keeps no file of collection art" },
        delete_from_server: { count: 1 },
      },
    });
    const clear = await screen.findByRole("button", { name: "Clear poster" });
    expect(
      screen.getByRole("tab", { name: "Poster" }).querySelector("[data-tone]"),
    ).toHaveAttribute("data-tone", "success");
    await fireEvent.click(clear);
    await answerConfirmation(true);
    await waitFor(() =>
      expect(sent(calls, "/assets/removal")).toEqual({
        target: { asset: "poster", collection_ids: [12] },
        removal: { forget: true, delete_file: false, delete_from_server: false },
      }),
    );
    expect(await screen.findByText(/Set a TMDB collection ID to browse/)).toBeVisible();
    // Choosing generated art sends its style, which the server generates from the title.
    await fireEvent.click(await screen.findByRole("button", { name: /generated/i }));
    await waitFor(() =>
      expect(
        calls.find(
          (call) =>
            call.init.method === "PUT" && call.url.endsWith("/api/collections/12/art/poster"),
        )?.init.body,
      ).toBe(JSON.stringify({ generated: "dark", title_only: false })),
    );
  });

  it("contributes a chosen poster as the picked style unless OvertureDB holds it as another", async () => {
    const own = "https://image.tmdb.org/t/p/original/own.jpg";
    const matte = "https://theposterdb.com/api/assets/2503";
    goToCollection(detail, "poster");
    const { calls } = open({
      "/api/collections/12": {
        ...detail,
        tmdb_collection_id: 10,
        poster_style: "individual",
        contributed_style: "overlay",
      },
      "/api/collections/12/art/poster/sources": {
        sources: {
          overturedb: [artCandidate({ url: matte, source: "tpdb", poster_style: "matte" })],
          tmdb: [artCandidate({ url: own })],
        },
        current_url: null,
      },
      "/api/collections/12/art/poster": { status: "ok" },
    });
    const picker = await screen.findByRole("radiogroup", { name: "Contribute to OvertureDB as" });
    // It starts from the first style the collection's OvertureDB posters take.
    expect(within(picker).getByRole("radio", { name: "Overlay" })).toBeChecked();
    await fireEvent.click(within(picker).getByRole("radio", { name: "Individual" }));
    const saves = () =>
      calls
        .filter((call) => call.init.method === "PUT" && call.url.endsWith("/art/poster"))
        .map((call) => JSON.parse(String(call.init.body)) as Record<string, unknown>);

    await fireEvent.click(
      await screen.findByRole("button", { name: /^Use artwork .* from TMDB$/ }),
    );
    await waitFor(() => expect(saves()).toHaveLength(1));
    await fireEvent.click(
      await screen.findByRole("button", { name: /^Use matte poster artwork .* from TPDb$/ }),
    );
    await waitFor(() => expect(saves()).toHaveLength(2));

    expect(saves().map((body) => [body.url, body.poster_style])).toEqual([
      [own, "individual"],
      [matte, "matte"],
    ]);
  });

  it.each([
    { button: "Move First down", expected: [2, 1] },
    { button: "Move Second up", expected: [2, 1] },
  ])("reorders members using $button", async ({ button, expected }) => {
    const { calls } = open({
      "/api/collections/12/members": {
        ...detail,
        order_type: "custom",
        member_ids: [2, 1],
      },
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));
    expect(await screen.findByRole("button", { name: "Move First up" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move Second down" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: button }));
    await waitFor(() =>
      expect(sent(calls, "PUT")).toEqual({ member_ids: expected, order_type: "custom" }),
    );
    await waitFor(() => expect(screen.getAllByRole("listitem")[0]).toHaveTextContent("Second"));
  });

  it("drops a member anywhere on another row of its library at that row's position", async () => {
    const all = [...members, { ...third, library_ids: ["movies"] }];
    const { calls } = open({
      "/api/collections/12": { ...detail, member_ids: all.map((member) => member.id) },
      "/api/library/items": { items: all },
      "/api/collections/12/members": {
        ...detail,
        order_type: "custom",
        member_ids: [2, 3, 1],
      },
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));
    await fireEvent.dragStart(await screen.findByRole("button", { name: "Drag First to reorder" }));
    const target = screen
      .getAllByRole("listitem")
      .find((row) => within(row).queryByRole("button", { name: "Remove Third from collection" }));
    if (!target) throw new Error("Third collection member is missing");
    await fireEvent.drop(target);
    await waitFor(() =>
      expect(sent(calls, "PUT")).toEqual({ member_ids: [2, 3, 1], order_type: "custom" }),
    );
  });

  it("lists members by library, moving each only among its library's", async () => {
    const held = [...members, third];
    const both = {
      ...detail,
      library_ids: ["movies", "other"],
      member_ids: held.map((member) => member.id),
    };
    open({
      "/api/collections/12": both,
      "/api/library/items": { items: held },
      "/api/library/libraries": [
        { id: "movies", title: "Films", media_type: "movie", server_id: 1, count: 2 },
        { id: "other", title: "Classics", media_type: "movie", server_id: 1, count: 1 },
      ],
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));

    const films = within(await screen.findByRole("region", { name: "Films members" }));
    const classics = within(screen.getByRole("region", { name: "Classics members" }));
    expect(films.getAllByRole("listitem")).toHaveLength(2);
    expect(classics.getByRole("button", { name: "Move Third up" })).toBeDisabled();
    expect(classics.getByRole("button", { name: "Move Third down" })).toBeDisabled();
  });

  it("keeps member search trimmed and excludes collection members", async () => {
    open({
      "/api/collections/12": { ...detail, member_ids: [1] },
      "/api/library/items": ({ url }: { url: string }) =>
        Response.json(url.includes("media_type=movie") ? { items: members } : { items: [] }),
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));
    const search = await screen.findByLabelText("Add item");
    await fireEvent.input(search, { target: { value: " ".repeat(3) } });
    expect(screen.queryByText("No matching library items.")).not.toBeInTheDocument();
    await fireEvent.input(search, { target: { value: "  SECOND  " } });
    expect(await screen.findByRole("button", { name: "Add Second" })).toBeInTheDocument();
    await fireEvent.input(search, { target: { value: " First " } });
    expect(screen.queryByRole("button", { name: "Add First" })).not.toBeInTheDocument();
  });

  it("keeps explicit sources when switching libraries and trims the submitted title", async () => {
    await navigate("/collections/new");
    const { calls } = open({
      "/api/library/libraries": [movieLibrary, { ...movieLibrary, id: "other", title: "Other" }],
      "/api/library/items": { items: [...members, third] },
      "/api/collections": { items: [addedCollection()] },
    });
    expect(screen.queryByLabelText("Search members")).toBeNull();
    await screen.findByRole("checkbox", { name: "Movies" });
    await onlyLibrary(screen, "Movies");
    await addTmdbTitles();
    await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
      target: { value: "Films" },
    });
    const submit = screen.getByRole("button", { name: "Save and Sync" });
    expect(submit).toBeDisabled();
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "  Saga  " } });
    expect(submit).toBeEnabled();
    await onlyLibrary(screen, "Other");
    expect(screen.getByRole("button", { name: "Save and Sync" })).toBeEnabled();
    expect(screen.getByLabelText("Criteria condition 1 TMDB IDs")).toHaveValue("11");
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));
    await waitFor(() =>
      expect(sent(calls, "/api/collections").items[0]).toMatchObject({
        title: "Saga",
        rule: {
          libraries: [
            {
              library_id: "other",
              criteria: {
                mode: "all",
                conditions: [
                  { kind: "source", operator: "is", source: { type: "tmdb_item", tmdb_ids: [11] } },
                ],
              },
            },
          ],
        },
      }),
    );
  });

  it("reports a refused collection creation and saves it again from the form", async () => {
    let attempts = 0;
    await navigate("/collections/new");
    open({
      "/api/collections": () =>
        ++attempts === 1
          ? Response.json({ detail: "Create refused" }, { status: 422 })
          : Response.json({ items: [addedCollection()] }),
    });
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "Saga" } });
    await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
      target: { value: "Films" },
    });
    await screen.findByRole("checkbox", { name: "Movies" });
    await onlyLibrary(screen, "Movies");
    await addTmdbTitles();
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Create refused");
    // The form's own buttons retry, with its checks and the choice to sync.
    await expect(
      screen.findByRole("button", { name: /^Retry/ }, { timeout: 300 }),
    ).rejects.toThrow();
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));
    await waitFor(() => expect(attempts).toBe(2));
    await waitFor(() => expect(route.pathname).toBe("/collections/12-saga"));
  });

  it("uses the active artwork slot for external artwork links", async () => {
    goToCollection(detail, "background");
    open({
      "/api/collections/12": { ...detail, tmdb_collection_id: 10 },
      "/api/collections/12/art/background/sources": { sources: {}, current_url: null },
    });
    expect(
      await screen.findByRole("tab", { name: "Background", selected: true }),
    ).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "TMDb" })).toHaveAttribute(
      "href",
      "https://www.themoviedb.org/collection/10/images/backdrops",
    );
  });

  it("keeps one header and predictable record actions while switching sections", async () => {
    open({
      "/api/collections/12/art/poster/sources": { sources: {}, current_url: null },
      "/api/themes/search": { results: [] },
    });
    const heading = await screen.findByRole("heading", { name: "Saga" });
    const recordActions = screen.getByRole("group", { name: "Record actions" });
    expect(screen.getAllByRole("main")).toHaveLength(1);
    expect(screen.getByRole("tab", { name: "Configure", selected: true })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Members" })).toBeInTheDocument();
    expect(screen.getByLabelText("TMDB collection ID")).toBeInTheDocument();
    await fireEvent.input(await screen.findByLabelText("Title"), {
      target: { value: "Unsaved title" },
    });
    expect(screen.getByLabelText("TMDB collection ID")).toBeInTheDocument();

    for (const section of ["Art", "Themes"] as const) {
      await fireEvent.click(screen.getByRole("tab", { name: section }));
      expect(await screen.findByRole("tab", { name: section, selected: true })).toBeInTheDocument();
      expect(screen.getByRole("heading", { name: "Saga" })).toBe(heading);
      expect(screen.getByRole("group", { name: "Record actions" })).toBe(recordActions);
      expect(
        within(recordActions)
          .getAllByRole("button")
          .map((button) => button.title),
      ).toEqual([
        "Open database record",
        "Unmonitored - click to monitor",
        "Export the collection as a file",
        "Orphan collection: stop managing it, keeping it on the server",
        "Delete collection",
      ]);
      expect(screen.queryByRole("tablist", { name: "Collection sections" })).toBeNull();
      expect(screen.queryByRole("region", { name: "TMDB collection match" })).toBeNull();
      if (section === "Art") {
        expect(screen.getByRole("tab", { name: "Poster", selected: true })).toBeInTheDocument();
        expect(
          await screen.findByRole("button", { name: "Paste URL & save as poster" }),
        ).toBeInTheDocument();
      } else {
        // The art tabs stay in place, with none selected outside the art view.
        const art = within(screen.getByRole("tablist", { name: "Art categories" }));
        expect(art.queryByRole("tab", { selected: true })).toBeNull();
        expect(screen.getByRole("link", { name: "Members" })).toBeInTheDocument();
        expect(screen.queryByRole("button", { name: /^Paste URL/ })).toBeNull();
      }
    }

    await fireEvent.click(screen.getByRole("tab", { name: "Configure" }));
    expect(await screen.findByLabelText("Title")).toHaveValue("Unsaved title");
  });

  it("opens the section a link names, however often, and no other", async () => {
    open({
      "/api/collections/12": { ...detail, lists_missing: true },
    });
    const link = await screen.findByRole("link", { name: "Members" });
    await fireEvent.click(link);
    const section = await screen.findByRole("button", { name: "Members", expanded: true });
    await waitFor(() => expect(link).toHaveAttribute("aria-current", "location"));
    // Looking at what is missing asks TMDB and MDBList, so only its own toggle opens it.
    expect(screen.getByRole("button", { name: "Missing", expanded: false })).toBeInTheDocument();

    await fireEvent.click(section);
    expect(section).toHaveAttribute("aria-expanded", "false");
    await fireEvent.click(link);
    await waitFor(() => expect(section).toHaveAttribute("aria-expanded", "true"));
  });

  it("keeps metadata and rule drafts when monitoring changes from the header", async () => {
    open({
      "/api/collections/12/monitored": { monitored: true },
    });
    await fireEvent.input(await screen.findByLabelText("Title"), {
      target: { value: "Unsaved title" },
    });
    await fireEvent.input(screen.getByLabelText("Summary"), {
      target: { value: "Unsaved summary" },
    });
    await fireEvent.input(screen.getByLabelText("Criteria condition 1 MDBList lists"), {
      target: { value: "draft/list" },
    });
    await fireEvent.click(screen.getByTitle("Unmonitored - click to monitor"));
    await screen.findByTitle("Monitored - click to unmonitor");
    expect(screen.getByLabelText("Criteria condition 1 MDBList lists")).toHaveValue("draft/list");

    expect(await screen.findByLabelText("Title")).toHaveValue("Unsaved title");
    expect(screen.getByLabelText("Summary")).toHaveValue("Unsaved summary");
  });
  it("adds a searched title as the last member", async () => {
    const { calls } = open({
      "/api/collections/12": { ...detail, member_ids: [1] },
      "/api/library/items": ({ url }: { url: string }) =>
        Response.json(url.includes("media_type=movie") ? { items: members } : { items: [] }),
      "/api/collections/12/members": { ...detail, member_ids: [1, 2] },
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));
    await fireEvent.input(await screen.findByLabelText("Add item"), {
      target: { value: "Second" },
    });

    await fireEvent.click(await screen.findByRole("button", { name: "Add Second" }));

    await waitFor(() => {
      const put = calls.find((call) => call.init.method === "PUT");
      expect(JSON.parse(String(put?.init.body))).toMatchObject({ member_ids: [1, 2] });
    });
  });

  it("orphans the collection once confirmed, keeping it on the server", async () => {
    const { calls } = open({
      "/api/collections/12/orphan": { ...detail, managed: false, rule: null },
    });
    const orphan = await screen.findByRole("button", { name: "Orphan collection" });

    await fireEvent.click(orphan);
    expect((await answerConfirmation(false)).title).toBe("Orphan collection?");
    expect(calls.some((call) => call.url.endsWith("/orphan"))).toBe(false);
    await fireEvent.click(orphan);
    await answerConfirmation(true);

    expect(await screen.findByText("Saga is no longer managed by Overture.")).toBeInTheDocument();
    expect(calls.filter((call) => call.url.endsWith("/orphan"))).toHaveLength(1);
  });

  it.each([
    ["server", "From Plex only"],
    ["both", "From Overture and Plex"],
  ] as const)("deletes the collection from the %s target chosen", async (target, label) => {
    const { calls } = open({
      "/api/collection-groups": [{ name: "Ungrouped", set: null }],
      "/api/collections/12": ({ init }: { init: RequestInit }) =>
        Response.json(init.method === "DELETE" ? { status: "deleted" } : detail),
    });
    await fireEvent.click(await screen.findByRole("button", { name: "Delete collection" }));
    // Nothing is deleted before the target is chosen.
    const dialog = within(await screen.findByRole("dialog", { name: "Delete collection?" }));
    expect(dialog.getByRole("button", { name: "Delete" })).toBeDisabled();
    expect(calls.some((call) => call.init.method === "DELETE")).toBe(false);
    await answerConfirmation(true, label);
    await waitFor(() => {
      const request = calls.find((call) => call.init.method === "DELETE");
      expect(request).toBeDefined();
      expect(new URL(request!.url, "http://localhost").searchParams.get("target")).toBe(target);
    });
  });

  it("can return explicit collection settings to inherited group defaults", async () => {
    const { calls } = open({
      "/api/collections/defaults": { visible_home: true, visible_library: true },
      "/api/collection-groups": [{ name: "Ungrouped", set: null }],
    });
    await screen.findByLabelText("Title");
    await fireEvent.click(screen.getByRole("button", { name: "Settings", expanded: false }));
    for (const [label, explicit] of [
      ["Sort", "Title (A to Z)"],
      ["Collection mode", "Hide collection"],
      ["Library recommended", "Show"],
      ["Home", "Hide"],
      ["Shared users' home", "Show"],
    ] as const) {
      const select = screen.getByLabelText(label);
      await chooseOption(select, explicit);
      await chooseOption(select, /^Default/);
      expect(select).toHaveTextContent(/^Default/);
    }
    // Only smart collections filter by user, so a regular one does not offer it.
    expect(screen.queryByLabelText("Collection filtering")).toBeNull();
    for (const label of ["Sort title", "Summary"]) {
      const input = screen.getByLabelText(label);
      await fireEvent.input(input, { target: { value: "Custom" } });
      await fireEvent.input(input, { target: { value: "" } });
    }
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      const saved = calls.find((call) => call.init.method === "PUT");
      expect(JSON.parse(String(saved?.init.body)).rule).toMatchObject({
        order_type: null,
        collection_mode: null,
        visible_library: null,
        visible_home: null,
        visible_shared: null,
        sort_title_format: null,
        summary_format: null,
      });
    });
  });

  it("links the collection's copies and its OvertureDB entry, and exports it", async () => {
    const copies = [
      {
        server_id: 1,
        server_item_id: "a",
        library_ids: ["1:movies"],
        state: "unconfirmed",
        reason: "Not confirmed until its next sync",
      },
      {
        server_id: 2,
        server_item_id: "b",
        library_ids: ["2:movies"],
        state: "behind",
        reason: "Its last sync failed: refused",
      },
    ];
    settingsState.load(
      appSettings({
        media_servers: mediaServers("plex", "jellyfin"),
        overturedb_browse: true,
      }),
    );
    const known = {
      ...detail,
      copies,
      tmdb_collection_id: 10,
      catalog_entry_key: "saga-10",
    } as never;
    goToCollection(detail, "theme");
    const { calls } = open({
      "/api/collections/12": known,
      "/api/collections/presets/export": { text: null, refused: [], warnings: [] },
      "/api/catalog/status": catalogStatus({ enabled: true }),
      "/api/catalog/collections/12/issue": { url: null },
      "/api/media-server/links": [
        { server_id: 1, item: "https://plex.test/{id}", collection: "https://plex.test/c/{id}" },
        { server_id: 2, item: "https://jf.test/{id}", collection: "https://jf.test/c/{id}" },
      ],
      "/api/library/items": { items: [] },
    });
    expect(await screen.findByText("Jellyfin unsynced")).toHaveAttribute(
      "title",
      "Its last sync failed: refused",
    );
    expect(screen.getByText("Plex not confirmed")).toHaveAttribute("data-tone", "muted");
    expect(await screen.findByRole("link", { name: "Open in Plex" })).toHaveAttribute(
      "href",
      "https://plex.test/c/a",
    );
    expect(screen.getByRole("link", { name: "Open in Jellyfin" })).toHaveAttribute(
      "href",
      "https://jf.test/c/b",
    );
    await waitFor(() =>
      expect(calls.some((call) => call.url === "/api/catalog/collections/12/issue")).toBe(true),
    );
    await fireEvent.click(screen.getByRole("button", { name: "Export collection" }));
    await waitFor(() => expect(calls.some((call) => call.url.includes("/export"))).toBe(true));
    await fireEvent.click(await screen.findByRole("button", { name: "Open in OvertureDB" }));
    await expect.poll(() => route.pathname).toContain("saga-10");
  });

  it("says where its art is not yet, opens each kind of it and clears all at once", async () => {
    const undelivered = {
      server_id: 1,
      channel: "upload",
      delivered: false,
      present: false,
    } as const;
    const art = withAsset(detail, "poster", {
      url: "https://example.test/poster.jpg",
      source: "tmdb",
      status: "partial",
      deliveries: [undelivered],
    } as never);
    goToCollection(detail, "poster");
    const { calls } = open({
      "/api/collections/12": art,
      "/api/assets/removal": { ids: [12], errors: {} },
      "/api/assets/removal-options": {
        forget: { count: 1 },
        delete_file: { count: 0 },
        delete_from_server: { count: 0 },
      },
    });
    const poster = await screen.findByRole("tab", { name: "Poster" });
    await waitFor(() =>
      expect(poster.closest("[role=presentation]")).toHaveAttribute("title", "Not yet on Plex"),
    );
    await fireEvent.click(screen.getByRole("tab", { name: "Background" }));
    await expect.poll(() => route.pathname).toContain("background");
    await fireEvent.click(screen.getByRole("button", { name: /^Clear (all )?art/i }));
    await answerConfirmation(true);
    await waitFor(() =>
      expect(sent(calls, "/assets/removal")).toMatchObject({
        target: { asset: "art", collection_ids: [12] },
      }),
    );
  });

  it("shows no themes until the collection's details load", async () => {
    const held = heldRoute();
    mockFetchRoutes({ "/api/collections/12": held.route });
    queryClient.setQueryData(listCollectionsOptions().queryKey, [detail]);
    goToCollection(detail, "theme");
    await expect.poll(() => route.pathname).toMatch(/themes$/);
    renderWithQueryClient(CollectionPage);
    expect(await screen.findByRole("heading", { name: "Saga" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).toBeNull();
    held.answer(detail);
    expect(await screen.findByRole("textbox")).toBeInTheDocument();
  });

  it("shows no form until the collection's details load", async () => {
    const held = heldRoute();
    mockFetchRoutes({ "/api/collections/12": held.route });
    queryClient.setQueryData(listCollectionsOptions().queryKey, [detail]);
    goToCollection(detail);
    renderWithQueryClient(CollectionPage);
    expect(await screen.findByRole("heading", { name: "Saga" })).toBeInTheDocument();
    expect(screen.queryByRole("form")).toBeNull();
    expect(document.querySelector("form")).toBeNull();
  });
});
