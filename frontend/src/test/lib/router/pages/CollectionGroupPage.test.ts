import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import CollectionGroupPage from "../../../../lib/router/pages/CollectionGroupPage.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { syncSelection } from "../../../../lib/stores/syncSelection.svelte";
import { mockFetchRoutes, type FetchCall, mockOutage } from "../../../helpers/fetch";
import {
  appSettings,
  collection,
  collectionCapabilities,
  mediaServers,
} from "../../../helpers/fixtures";
import { answerConfirmation } from "../../../helpers/notifications";
import { chooseOption, renderWithQueryClient, retryEach } from "../../../helpers/render";

const LIBRARIES = [
  { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 3 },
  { id: "shows", title: "Shows", media_type: "show", server_id: 1, count: 2 },
];
const DECADES = {
  dimension: "decade",
  library_ids: ["movies"],
  include: [],
  exclude: [],
  top: null,
  title_format: "{value}s",
  strip_prefix: "",
  strip_suffix: "",
  criteria: { mode: "all", conditions: [], groups: [] },
  smart: false,
  custom_values: [],
  aliases: [],
};

type GroupRoutes = { policy?: Record<string, unknown>; routes?: Record<string, unknown> };

/** The group page's API, the group answering *policy* and taking what is saved; *routes* replace its answers. */
function mockGroup({ policy = {}, routes = {} }: GroupRoutes = {}) {
  return mockFetchRoutes({
    "/api/library/libraries": LIBRARIES,
    "/api/collections": [
      collection({ id: 12, title: "Saga", collection_group: "Weekend", media_types: ["movie"] }),
    ],
    "/api/collection-groups": [
      { name: "Films", set: null },
      { name: "Weekend", set: null },
    ],
    "/api/collections/defaults": {},
    "/api/collections/capabilities": collectionCapabilities(),
    "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
      Response.json(init.method === "PUT" ? JSON.parse(String(init.body)) : policy),
    ...routes,
  });
}

function saved(calls: FetchCall[]) {
  const call = calls.find((each) => each.init.method === "PUT");
  return call ? (JSON.parse(String(call.init.body)) as Record<string, unknown>) : null;
}

async function openGroup() {
  await navigate("/collections/groups/:groupName", { params: { groupName: "Weekend" } });
  renderWithQueryClient(CollectionGroupPage);
}

describe("collection group page", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
  });

  it("lays a group out as a collection is, and lists its collections", async () => {
    mockGroup();
    await openGroup();
    for (const name of ["Group setup", "Group members", "Group settings", "Group schedule"]) {
      expect(await screen.findByRole("region", { name })).toBeInTheDocument();
    }
    // A plain group has no set to edit.
    expect(screen.queryByRole("region", { name: "Group content" })).toBeNull();
    // A group opens as a collection does: its Setup open, every other section closed.
    expect(screen.getByRole("button", { name: "Setup", expanded: true })).toBeInTheDocument();
    for (const name of ["Members", "Settings", "Active dates"]) {
      expect(screen.getByRole("button", { name, expanded: false })).toBeInTheDocument();
    }
    await fireEvent.click(screen.getByRole("button", { name: "Members" }));
    const members = within(screen.getByRole("list", { name: "Collections in the group" }));
    await fireEvent.click(members.getByRole("button", { name: /Saga/ }));
    await waitFor(() => expect(route.pathname).toBe("/collections/12-saga"));
  });

  it("saves group defaults in Overture alone, leaving the server to the next sync", async () => {
    const { calls } = mockGroup({ policy: { minimum_items: 3, sort_title_format: null } });
    await openGroup();
    await fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    await fireEvent.input(await screen.findByLabelText("Minimum members"), {
      target: { value: "2" },
    });
    await chooseOption(screen.getByLabelText("Below minimum"), "Keep on server");
    await fireEvent.input(screen.getByRole("textbox", { name: "Sort title" }), {
      target: { value: "+{title}" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(saved(calls)).not.toBeNull());
    expect(saved(calls)).toMatchObject({
      minimum_items: 2,
      delete_below_minimum: false,
      sort_title_format: "+{title}",
    });
    expect(calls.find((call) => call.init.method === "PUT")?.url).toBe(
      "/api/collection-groups/Weekend?new_set=false",
    );
    expect(
      await screen.findByText('Saved "Weekend". Its collections get it with their next sync.'),
    ).toBeInTheDocument();
    expect(uiState.openPopup).toBeNull();
  });

  it("saves a Plex group's separator, then opens Sync with only the group", async () => {
    const { calls } = mockGroup();
    await openGroup();
    await fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    await fireEvent.click(await screen.findByRole("checkbox", { name: "Separator" }));
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));
    await waitFor(() => expect(saved(calls)).toMatchObject({ separator: true }));
    await waitFor(() => expect(uiState.openPopup).toBe("operations"));
    expect(syncSelection.collections.groups).toEqual(["Weekend"]);
    uiState.closePopup();
  });

  it("keeps group edits when the group is fetched again", async () => {
    let served = { sort_title_format: null as string | null };
    const { calls } = mockGroup({
      routes: { "/api/collection-groups/Weekend": () => Response.json(served) },
    });
    await openGroup();
    await fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    const sortTitle = await screen.findByRole("textbox", { name: "Sort title" });
    await fireEvent.input(sortTitle, { target: { value: "+{title}" } });
    // A sync elsewhere refreshes the group, with data that differs from what was loaded.
    served = { sort_title_format: "01_{title}" };
    const fetched = calls.length;
    await queryClient.invalidateQueries();
    await waitFor(() =>
      expect(
        calls.slice(fetched).some((call) => call.url === "/api/collection-groups/Weekend"),
      ).toBe(true),
    );
    expect(screen.getByRole("textbox", { name: "Sort title" })).toHaveValue("+{title}");
  });

  it("stops a set at once, after asking, keeping it when cancelled", async () => {
    const { calls } = mockGroup({ policy: { generator: DECADES, minimum_items: 2 } });
    await openGroup();
    expect(await screen.findByRole("region", { name: "Group content" })).toBeInTheDocument();
    expect(screen.getByLabelText(/^Title template/)).toHaveValue("{value}s");

    await fireEvent.click(screen.getByRole("button", { name: "Stop the set..." }));
    await answerConfirmation(false);
    expect(screen.getByRole("region", { name: "Group content" })).toBeInTheDocument();
    expect(saved(calls)).toBeNull();

    await fireEvent.click(screen.getByRole("button", { name: "Stop the set..." }));
    await answerConfirmation(true);
    await waitFor(() => expect(saved(calls)).toMatchObject({ generator: null, minimum_items: 2 }));
  });

  it("renames the group and opens it under its new name", async () => {
    const { calls } = mockGroup({
      routes: {
        "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
          Response.json(init.method === "PATCH" ? { status: "ok" } : {}),
      },
    });
    await openGroup();
    await fireEvent.input(await screen.findByLabelText("Name"), { target: { value: "Evenings" } });
    await fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    await waitFor(() => expect(route.pathname).toBe("/collections/groups/Evenings"));
    const renamed = calls.find((call) => call.init.method === "PATCH");
    expect(JSON.parse(String(renamed?.init.body))).toEqual({ name: "Evenings" });
  });

  it("deletes the group, asking first what happens to its collections", async () => {
    const { calls } = mockGroup({
      routes: {
        "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
          Response.json(init.method === "DELETE" ? { collection_ids: [12], errors: {} } : {}),
      },
    });
    await openGroup();
    // The group says what it holds before it is deleted.
    await screen.findByText("1 collection");
    await fireEvent.click(screen.getByRole("button", { name: "Delete group" }));
    await answerConfirmation(true, "Move them to Films");
    await waitFor(() => expect(route.pathname).toBe("/collections"));
    const deleted = calls.find((call) => call.init.method === "DELETE");
    expect(JSON.parse(String(deleted?.init.body))).toEqual({ collections: "move", group: "Films" });
  });

  it("keeps a group with the collections that failed to go, naming them and why", async () => {
    mockGroup({
      routes: {
        "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
          Response.json(
            init.method === "DELETE"
              ? { collection_ids: [], errors: { 12: "Plex refused the request" } }
              : {},
          ),
      },
    });
    await openGroup();
    await screen.findByText("1 collection");
    await fireEvent.click(screen.getByRole("button", { name: "Delete group" }));
    await answerConfirmation(true, "Orphan them");

    expect(
      await screen.findByText(
        "The group was kept, as 1 collection failed: Saga: Plex refused the request",
      ),
    ).toBeInTheDocument();
    expect(route.pathname).toBe("/collections/groups/Weekend");
  });

  it("adds collections of other groups, keeping those that failed ticked", async () => {
    const { calls } = mockGroup({
      routes: {
        "/api/collections": [
          collection({ id: 13, title: "Alien", collection_group: "Films" }),
          collection({ id: 14, title: "Dune", collection_group: "Films" }),
        ],
        "/api/collections/bulk-operation": {
          collection_ids: [13],
          errors: { 14: "It has no group" },
        },
      },
    });
    await openGroup();
    await fireEvent.click(await screen.findByRole("button", { name: "Members" }));
    await fireEvent.click(await screen.findByRole("checkbox", { name: "Alien" }));
    await fireEvent.click(screen.getByRole("checkbox", { name: "Dune" }));
    await fireEvent.click(screen.getByRole("button", { name: "Add 2 collections" }));

    expect(
      await screen.findByText(
        'Added 1 collection to "Weekend". They get its settings with their next sync. 1 failed: Dune: It has no group',
      ),
    ).toBeInTheDocument();
    const moved = calls.find((call) => call.url === "/api/collections/bulk-operation");
    expect(JSON.parse(String(moved?.init.body))).toEqual({
      collection_ids: [13, 14],
      operation: "set_group",
      collection_group: "Weekend",
    });
    expect(await screen.findByRole("button", { name: "Add 1 collection" })).toBeEnabled();
  });

  it("moves a deleted group's collections to the group chosen", async () => {
    const { calls } = mockGroup({
      routes: {
        "/api/collection-groups": [
          { name: "Anime", set: null },
          { name: "Weekend", set: null },
        ],
        "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
          Response.json(init.method === "DELETE" ? { collection_ids: [12], errors: {} } : {}),
      },
    });
    await openGroup();
    // The group says what it holds before it is deleted.
    await screen.findByText("1 collection");
    await fireEvent.click(screen.getByRole("button", { name: "Delete group" }));
    await answerConfirmation(true, "Move them to Anime");
    await waitFor(() => expect(calls.some((call) => call.init.method === "DELETE")).toBe(true));
    const deleted = calls.find((call) => call.init.method === "DELETE");
    expect(JSON.parse(String(deleted?.init.body))).toEqual({ collections: "move", group: "Anime" });
  });

  it("stays on the group when renaming it is refused, saying why", async () => {
    mockGroup({
      routes: {
        "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
          init.method === "PATCH"
            ? Response.json({ detail: "A group named Anime already exists" }, { status: 409 })
            : Response.json({}),
      },
    });
    await openGroup();
    await fireEvent.input(await screen.findByLabelText("Name"), { target: { value: "Anime" } });
    await fireEvent.click(screen.getByRole("button", { name: "Rename" }));
    expect(await screen.findByText(/A group named Anime already exists/)).toBeInTheDocument();
    expect(route.pathname).toBe("/collections/groups/Weekend");
  });

  it("exports the group, naming what it left out", async () => {
    const createObjectURL = vi.fn(() => "blob:file");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }));
    const { calls } = mockGroup({
      routes: {
        "/api/collections/presets/export": {
          text: '{"preset_version": 1, "groups": [{"name": "Weekend"}]}',
          count: 1,
          refused: [{ title: "Local", reason: "It tests folder, which only this install has" }],
          warnings: [],
        },
      },
    });
    await openGroup();
    await fireEvent.click(await screen.findByRole("button", { name: "Export group" }));
    expect(
      await screen.findByText("Left out Local: It tests folder, which only this install has"),
    ).toBeInTheDocument();
    expect(createObjectURL).toHaveBeenCalledOnce();
    const exported = calls.find((call) => call.url === "/api/collections/presets/export");
    expect(JSON.parse(String(exported?.init.body))).toEqual({ groups: ["Weekend"] });
    vi.unstubAllGlobals();
  });

  it("links the issue that contributes the group as a preset, filled in", async () => {
    const issue = "https://github.com/AutoGitr/OvertureDB/issues/new?template=preset.yml";
    const { calls } = mockGroup({
      routes: {
        "/api/collections/presets/issue": {
          url: issue,
          notes: ["Describe the preset and choose its category"],
        },
      },
    });
    await openGroup();
    const link = await screen.findByRole("link", { name: "GitHub" });
    expect(link).toHaveAttribute("href", issue);
    expect(link).toHaveAttribute(
      "title",
      "Contribute to OvertureDB as a preset on GitHub\nDescribe the preset and choose its category",
    );
    const asked = calls.find((call) => call.url.startsWith("/api/collections/presets/issue"));
    expect(new URL(asked?.url ?? "", "https://test").searchParams.get("group")).toBe("Weekend");
  });

  it("says why nothing could be exported, and when exporting fails", async () => {
    let refusing = true;
    mockGroup({
      routes: {
        "/api/collections/presets/export": () =>
          refusing
            ? Response.json({
                text: null,
                count: 0,
                refused: [{ title: "Weekend", reason: "No such group" }],
                warnings: [],
                issue: null,
              })
            : Response.json({ detail: "Export failed" }, { status: 500 }),
      },
    });
    await openGroup();
    await fireEvent.click(await screen.findByRole("button", { name: "Export group" }));
    expect(await screen.findByText("Left out Weekend: No such group")).toBeInTheDocument();
    refusing = false;
    await fireEvent.click(screen.getByRole("button", { name: "Export group" }));
    expect(await screen.findByText(/Export failed/)).toBeInTheDocument();
  });

  it("deletes a group without collections once confirmed, with no choice to make", async () => {
    const { calls } = mockGroup({
      routes: {
        "/api/collections": [],
        "/api/collection-groups/Weekend": ({ init }: FetchCall) =>
          Response.json(init.method === "DELETE" ? { collection_ids: [], errors: {} } : {}),
      },
    });
    await openGroup();
    await screen.findByText(
      "None yet: add collections below, or choose this group in a collection's Setup.",
    );
    await fireEvent.click(screen.getByRole("button", { name: "Delete group" }));
    await answerConfirmation(true);
    await waitFor(() => expect(route.pathname).toBe("/collections"));
    const deleted = calls.find((call) => call.init.method === "DELETE");
    expect(JSON.parse(String(deleted?.init.body))).toEqual({});
  });

  it("offers to read the libraries again when they could not be", async () => {
    const outage = mockOutage({
      "/api/library/libraries": LIBRARIES,
      "/api/collections": [],
      "/api/collection-groups": [{ name: "Weekend", set: null }],
      "/api/collections/defaults": {},
      "/api/collections/capabilities": collectionCapabilities(),
      "/api/collection-groups/Weekend": {},
    });
    await openGroup();
    await screen.findByRole("button", { name: "Retry libraries" });
    outage.restore();
    await retryEach("libraries");
  });

  it("changes what a set splits by and which libraries it covers", async () => {
    const { calls } = mockGroup({ policy: { generator: DECADES } });
    await openGroup();
    expect(await screen.findByText("Set: Decades")).toBeInTheDocument();
    const libraries = within(await screen.findByRole("group", { name: "Libraries" }));
    await fireEvent.click(await libraries.findByRole("checkbox", { name: "Shows" }));
    await fireEvent.click(libraries.getByRole("checkbox", { name: "Movies" }));
    await fireEvent.click(libraries.getByRole("checkbox", { name: "Select all libraries" }));
    await chooseOption(screen.getByLabelText("Split by"), "Genres");
    await fireEvent.input(screen.getByLabelText(/^Title template/), {
      target: { value: "{value} films" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(saved(calls)).toMatchObject({
        generator: {
          dimension: "genre",
          library_ids: expect.arrayContaining(["movies", "shows"]),
          title_format: "{value} films",
        },
      }),
    );
  });

  it("names a set's split by its key until the server has named it", async () => {
    mockGroup({
      policy: { generator: DECADES },
      routes: {
        "/api/collections/capabilities": () =>
          Response.json({ detail: "Plex is away" }, { status: 400 }),
      },
    });
    await openGroup();
    expect(await screen.findByText("Set: decade")).toBeInTheDocument();
  });

  it("opens a section from its link, again when it is the one in the URL", async () => {
    mockGroup();
    await openGroup();
    const settings = await screen.findByRole("link", { name: "Settings" });
    await fireEvent.click(settings);
    const toggle = await screen.findByRole("button", { name: "Settings", expanded: true });
    await fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await fireEvent.click(settings);
    await waitFor(() => expect(toggle).toHaveAttribute("aria-expanded", "true"));
  });

  it("reads a group that failed to load again", async () => {
    let down = true;
    mockGroup({
      routes: {
        "/api/collection-groups/Weekend": () =>
          down ? Response.json({ detail: "Down" }, { status: 400 }) : Response.json({}),
      },
    });
    await openGroup();
    await screen.findByRole("button", { name: "Retry group" });
    expect(screen.queryByRole("region", { name: "Group setup" })).toBeNull();
    down = false;
    await retryEach("group");
    expect(await screen.findByRole("region", { name: "Group setup" })).toBeInTheDocument();
  });

  it("reads again what the group inherits and its servers can do", async () => {
    let down = true;
    const unlessDown = (body: unknown) => () =>
      down ? Response.json({ detail: "Away" }, { status: 400 }) : Response.json(body);
    mockGroup({
      routes: {
        "/api/collections/defaults": unlessDown({}),
        "/api/collections/capabilities": unlessDown(collectionCapabilities()),
      },
    });
    await openGroup();
    await screen.findByRole("button", { name: "Retry collection defaults" });
    await screen.findByRole("button", { name: "Retry collection options" });
    down = false;
    await retryEach("collection defaults", "collection options");
  });

  it("makes a custom set's collections smart, with criteria of their own", async () => {
    const custom = {
      ...DECADES,
      dimension: "custom",
      custom_values: [
        {
          name: "Epics",
          criteria: {
            movie: {
              mode: "all",
              conditions: [{ kind: "field", field: "year", operator: "gt", value: 1950 }],
              groups: [],
            },
          },
        },
      ],
    };
    const { calls } = mockGroup({ policy: { generator: custom } });
    await openGroup();
    expect(await screen.findByDisplayValue("Epics")).toBeInTheDocument();
    expect(await screen.findByDisplayValue("1950")).toBeInTheDocument();
    await fireEvent.click(await screen.findByLabelText("Smart"));
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saved(calls)).toMatchObject({ generator: { smart: true } }));
  });

  it("loads the group again once its preset's changes are taken", async () => {
    const use = {
      preset_id: "decades",
      preset_title: "Decades",
      item: "Weekend",
      collection_id: null,
      group: "Weekend",
      changes: ["what the set makes"],
      gone: false,
    };
    const { calls } = mockGroup({
      policy: { generator: DECADES },
      routes: {
        "/api/collections/presets/uses": { uses: [use], error: null },
        "/api/collections/presets/uses/review": { ...use, changes: [] },
      },
    });
    await openGroup();
    const reads = () =>
      calls.filter((call) => call.url.startsWith("/api/collection-groups/Weekend")).length;
    const take = await screen.findByRole("button", { name: "Take changes" });
    const before = reads();
    await fireEvent.click(take);
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
  });
});
