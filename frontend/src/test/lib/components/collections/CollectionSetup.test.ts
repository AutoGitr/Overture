import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import CollectionPage from "../../../../lib/router/pages/CollectionPage.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { goToCollectionView, navigate, route, sidebarGroup } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import {
  appSettings,
  collectionCapabilities,
  collectionDetail,
  mediaSummary as mediaItem,
  mediaServers,
} from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";
import { listCollectionPresetsOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import type { PresetListing } from "../../../../generated/rest/types.gen";
import { uiState } from "../../../../lib/stores/uiState.svelte";
import { syncSelection } from "../../../../lib/stores/syncSelection.svelte";

const member = mediaItem({ id: 1, title: "First", library_id: "movies", server_item_id: "m1" });
const detail = collectionDetail({
  id: 12,
  title: "Saga",
  library_ids: ["movies"],
  member_ids: [member.id],
});
const libraries = [
  { id: "movies", title: "Movies", media_type: "movie", server_id: 1, count: 1 },
  { id: "other", title: "Other movies", media_type: "movie", server_id: 1, count: 1 },
];
function mockPage(overrides: Record<string, unknown> = {}) {
  return mockFetchRoutes({
    "/api/library/libraries": libraries,
    "/api/library/items": { items: [member], total: 1 },
    "/api/collection-groups": [{ name: "Franchises", set: null }],
    "/api/collections/defaults": {
      minimum_items: 1,
      sort_title_format: "01_{title}",
      summary_format: "From {group}",
    },
    "/api/collections/capabilities": collectionCapabilities(),
    "/api/collections/12": detail,
    "/api/collections": ({ init }: { init: RequestInit }) =>
      Response.json(init.method === "POST" ? detail : []),
    "/api/collections/presets": { generated_at: null, presets: [], error: null },
    ...overrides,
  });
}

async function createPage() {
  await navigate("/collections/new");
  renderWithQueryClient(CollectionPage);
  await fireEvent.click(await screen.findByRole("checkbox", { name: "Movies" }));
}

function postedBody(calls: { url: string; init: RequestInit }[], path: string) {
  const call = calls.find(
    (entry) => entry.url.split("?", 1)[0] === path.split("?", 1)[0] && entry.init.method !== "GET",
  );
  return JSON.parse(String(call?.init.body));
}

const ACTION = {
  mode: "all",
  conditions: [{ kind: "field", field: "genre", operator: "is", value: "Holiday" }],
  groups: [],
};

/** A preset as the gallery lists it, with only the fields the form reads. */
const SEASONAL = {
  id: "holidays",
  preset: {
    id: "holidays",
    title: "Holidays",
    description: "Holiday titles.",
    category: "seasonal",
    tags: [],
    media_types: ["movie"],
  },
  file: {
    preset_version: 1,
    preset: null,
    groups: [
      { name: "Holidays", generator: null, minimum_items: 2, delete_when_inactive: null },
      {
        name: "Decades",
        minimum_items: 3,
        generator: {
          dimension: "decade",
          media_types: ["movie"],
          title_format: "{value}s",
          criteria: { mode: "all", conditions: [], groups: [] },
        },
      },
    ],
    collections: [
      {
        title: "Christmas",
        collection_group: "Holidays",
        active_start_mmdd: "12-01",
        active_end_mmdd: "12-26",
        sort_title: "{Christmas}",
        summary: "",
        criteria: { movie: ACTION },
        minimum_items: null,
        smart: false,
        limit: null,
        art: { poster: { url: "https://example.org/christmas.jpg", style: "individual" } },
      },
    ],
  },
  setup: ["Set TMDB_READ_ACCESS_TOKEN to use TMDB"],
  problem: null,
  preview_url: null,
} as unknown as PresetListing;

/** Choose exactly one library in Setup's Libraries. */
async function onlyLibrary(scope: Pick<typeof screen, "getByRole">, name: string) {
  const picker = within(scope.getByRole("group", { name: "Libraries" }));
  const chosen = picker.getByRole("checkbox", { name });
  for (const box of picker.getAllByRole<HTMLInputElement>("checkbox")) {
    if (box.checked !== (box === chosen)) await fireEvent.click(box);
  }
}

describe("collection setup flow", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
    );
  });

  it("adapts Setup to a collection or a set, with no tab rows while new", async () => {
    mockPage();
    await createPage();
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    expect(setup.getByRole("group", { name: "Libraries" })).toBeInTheDocument();
    for (const name of ["Title", "Group"]) {
      expect(setup.getByLabelText(name)).toBeInTheDocument();
    }
    expect(setup.queryByLabelText(/^Start from/)).toBeNull();
    expect(setup.queryByLabelText("Save as preset")).toBeNull();
    expect(setup.queryByLabelText("Split by")).toBeNull();
    expect(setup.queryByLabelText("TMDB collection ID")).toBeNull();
    expect(screen.queryByRole("tablist", { name: "Detail modes" })).toBeNull();
    expect(screen.queryByRole("navigation", { name: "Configure sections" })).toBeNull();

    await fireEvent.click(setup.getByLabelText("One per value"));
    expect(setup.queryByLabelText("Title")).toBeNull();
    expect(setup.getByRole("combobox", { name: /^Group/ })).toBeRequired();
    // Both kinds share their sections; a set's Title is a template.
    for (const name of ["Collection content", "Collection settings", "Collection schedule"]) {
      expect(screen.getByRole("region", { name })).toBeInTheDocument();
    }
    expect(setup.getByLabelText(/^Title template/)).toHaveValue("{value}s");
    // Create comes first, then Split by, which names the group.
    const labels = setup
      .getAllByText(/^(Create|Split by|Libraries)$/)
      .map((label) => label.textContent);
    expect(labels).toEqual(["Create", "Split by", "Libraries"]);
    expect(setup.getByLabelText("Split by")).toHaveTextContent("Decades");
    expect(setup.getByRole("combobox", { name: /^Group/ })).toHaveValue("Decades");
  });

  it("keeps the chosen preset shown when the presets are fetched again", async () => {
    mockPage({
      "/api/collections/presets": () =>
        Response.json({ generated_at: null, presets: [SEASONAL], error: null }),
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await chooseOption(await setup.findByLabelText("Presets"), /^Decades/);
    expect(setup.getByLabelText("Presets")).toHaveTextContent("Decades");

    await queryClient.refetchQueries();

    expect(setup.getByLabelText("Presets")).toHaveTextContent("Decades");
  });

  it("fills a set from a preset in every library of its kind, on every server", async () => {
    settingsState.load(
      appSettings({ media_servers: mediaServers("plex", "jellyfin"), collections_supported: true }),
    );
    const { calls } = mockPage({
      "/api/library/libraries": [
        ...libraries,
        { id: "jf-movies", title: "Movies", media_type: "movie", server_id: 2, count: 1 },
        { id: "jf-shows", title: "Shows", media_type: "show", server_id: 2, count: 1 },
      ],
      "/api/collections/presets": { generated_at: null, presets: [SEASONAL], error: null },
      "/api/collection-groups/Decades": ({ init }: { init: RequestInit }) =>
        Response.json(init.method === "PUT" ? JSON.parse(String(init.body)) : {}),
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    // Presets come first, grouped by category, then what to create.
    const labels = setup.getAllByText(/^(Presets|Create)$/).map((label) => label.textContent);
    expect(labels).toEqual(["Presets", "Create"]);
    await chooseOption(await setup.findByLabelText("Presets"), /^Decades/);

    expect(setup.getByLabelText("One per value")).toBeChecked();
    expect(setup.getByRole("combobox", { name: /^Group/ })).toHaveValue("Decades");
    // Every movie library on both servers, and no show library.
    const boxes = within(setup.getByRole("group", { name: "Libraries" }));
    expect(
      boxes.getAllByRole("checkbox", { name: /Movies|Other movies/, checked: true }),
    ).toHaveLength(3);
    expect(boxes.queryAllByRole("checkbox", { name: "Shows", checked: true })).toHaveLength(0);
    expect(setup.getByText("Set TMDB_READ_ACCESS_TOKEN to use TMDB")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sidebarGroup()).toBe("Decades"));
    expect(postedBody(calls, "/api/collection-groups/Decades")).toMatchObject({
      minimum_items: 3,
      generator: { dimension: "decade", library_ids: ["movies", "other", "jf-movies"] },
    });
    // OvertureDB's later changes to the set are tracked.
    await waitFor(() =>
      expect(postedBody(calls, "/api/collections/presets/uses")).toEqual({
        group: "Decades",
        preset_id: "holidays",
        item: "Decades",
      }),
    );
  });

  it.each([
    ["plex", true],
    ["jellyfin", false],
  ] as const)("fills a smart preset's set on %s as smart: %s", async (server, smart) => {
    settingsState.load(
      appSettings({ media_servers: mediaServers(server), collections_supported: true }),
    );
    const smartDecades = {
      ...SEASONAL,
      file: {
        ...SEASONAL.file,
        groups: SEASONAL.file!.groups.map((group) =>
          group.generator ? { ...group, generator: { ...group.generator, smart: true } } : group,
        ),
      },
    } as PresetListing;
    const { calls } = mockPage({
      "/api/collections/presets": { generated_at: null, presets: [smartDecades], error: null },
      "/api/collection-groups/Decades": ({ init }: { init: RequestInit }) =>
        Response.json(init.method === "PUT" ? JSON.parse(String(init.body)) : {}),
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await chooseOption(await setup.findByLabelText("Presets"), /^Decades/);
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(postedBody(calls, "/api/collection-groups/Decades")).toMatchObject({
        generator: { dimension: "decade", smart },
      }),
    );
  });

  it("fills a collection from a preset, its group's missing defaults and its art", async () => {
    const { calls } = mockPage({
      "/api/collections/presets": { generated_at: null, presets: [SEASONAL], error: null },
      "/api/collection-groups/Holidays": ({ init }: { init: RequestInit }) =>
        Response.json(
          init.method === "PUT"
            ? JSON.parse(String(init.body))
            : { minimum_items: null, delete_when_inactive: true },
        ),
      "/api/collections/12/art/poster": { status: "ok" },
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await chooseOption(await setup.findByLabelText("Presets"), /^Christmas/);

    expect(setup.getByLabelText("Title")).toHaveValue("Christmas");
    expect(setup.getByText(/Saving gives the group "Holidays"/)).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(calls.some((call) => call.url === "/api/collections/12/art/poster")).toBe(true),
    );
    // The group keeps what it set; only what it leaves at Default is filled.
    expect(postedBody(calls, "/api/collection-groups/Holidays")).toEqual({
      minimum_items: 2,
      delete_when_inactive: true,
    });
    const created = postedBody(calls, "/api/collections");
    expect(created).toMatchObject({
      title: "Christmas",
      collection_group: "Holidays",
      rule: {
        active_start_mmdd: "12-01",
        // A sort title is kept as written, and an empty summary is the group's.
        sort_title_format: "{{Christmas}}",
        summary_format: null,
        // How it is shown is this install's own, so the collection inherits it.
        visible_home: null,
        libraries: [
          { library_id: "movies", criteria: ACTION },
          { library_id: "other", criteria: ACTION },
        ],
      },
    });
    expect(postedBody(calls, "/api/collections/12/art/poster")).toEqual({
      url: "https://example.org/christmas.jpg",
      poster_style: "individual",
    });
    expect(postedBody(calls, "/api/collections/presets/uses")).toEqual({
      collection_id: 12,
      preset_id: "holidays",
      item: "Christmas",
    });
  });

  it("adds several presets at once, each as choosing it alone and saving would", async () => {
    const { calls } = mockPage({
      "/api/collections/presets": { generated_at: null, presets: [SEASONAL], error: null },
      "/api/collection-groups/Decades": ({ init }: { init: RequestInit }) =>
        Response.json(init.method === "PUT" ? JSON.parse(String(init.body)) : {}),
      "/api/collection-groups/Holidays": ({ init }: { init: RequestInit }) =>
        Response.json(
          init.method === "PUT" ? JSON.parse(String(init.body)) : { minimum_items: null },
        ),
      "/api/collections/12/art/poster": { status: "ok" },
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await fireEvent.click(await setup.findByLabelText("Presets"));
    const listbox = within(await screen.findByRole("listbox"));
    // One fills the form; a second turns the choice into adding each as it is.
    await fireEvent.click(await listbox.findByRole("option", { name: /^Decades/ }));
    expect(setup.queryByRole("button", { name: /^Add/ })).toBeNull();
    await fireEvent.click(listbox.getByRole("option", { name: /^Christmas/ }));
    expect(listbox.getByRole("option", { name: /^Christmas/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(setup.getByLabelText("Presets")).toHaveTextContent("2 selected");
    await fireEvent.click(setup.getByRole("button", { name: "Add 2" }));

    await waitFor(() =>
      expect(
        calls.filter(
          (call) => call.url === "/api/collections/presets/uses" && call.init.method === "POST",
        ),
      ).toHaveLength(2),
    );
    // Saving only records them; it never reads every collection's preset.
    expect(
      calls.some((call) => call.url === "/api/collections/presets/uses" && !call.init.method),
    ).toBe(false);
    expect(postedBody(calls, "/api/collection-groups/Decades")).toMatchObject({
      generator: { dimension: "decade", library_ids: ["movies", "other"] },
    });
    expect(postedBody(calls, "/api/collections")).toMatchObject({
      title: "Christmas",
      collection_group: "Holidays",
    });
  });

  it("names every preset that failed beside what it added", async () => {
    mockPage({
      "/api/collections/presets": { generated_at: null, presets: [SEASONAL], error: null },
      "/api/collection-groups/Decades": ({ init }: { init: RequestInit }) =>
        init.method === "PUT"
          ? Response.json({ detail: "That group is a set" }, { status: 409 })
          : Response.json({}),
      "/api/collection-groups/Holidays": { minimum_items: 2 },
      "/api/collections/12/art/poster": () =>
        Response.json({ detail: "The image is gone" }, { status: 502 }),
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await fireEvent.click(await setup.findByLabelText("Presets"));
    const listbox = within(await screen.findByRole("listbox"));
    await fireEvent.click(await listbox.findByRole("option", { name: /^Decades/ }));
    await fireEvent.click(listbox.getByRole("option", { name: /^Christmas/ }));
    await fireEvent.click(setup.getByRole("button", { name: "Add 2" }));

    expect(
      await screen.findByText(
        "Added 1 preset collection or set. Sync to put them on the server. 2 failed: " +
          "Decades: That group is a set; Christmas: saved, but not its art: The image is gone",
      ),
    ).toBeInTheDocument();
  });

  it("offers a loaded file's collections and sets beside the presets", async () => {
    const { calls } = mockPage({
      "/api/collections/presets/file": { ...SEASONAL, id: "file", preset: null, setup: [] },
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    const file = new File([JSON.stringify(SEASONAL.file)], "export.json", {
      type: "application/json",
    });
    await fireEvent.change(setup.getByLabelText("Load file"), { target: { files: [file] } });
    await waitFor(() =>
      expect(calls.some((call) => call.url === "/api/collections/presets/file")).toBe(true),
    );
    await fireEvent.click(setup.getByLabelText("Presets"));
    const listbox = await screen.findByRole("listbox");
    expect(within(listbox).getByText("From file")).toBeInTheDocument();
    await fireEvent.click(within(listbox).getByRole("option", { name: /^Christmas/ }));
    expect(setup.getByLabelText("Title")).toHaveValue("Christmas");
  });

  it("starts with only Setup and Content expanded and opens sections from any view", async () => {
    mockPage();
    goToCollectionView(detail, "art");
    renderWithQueryClient(CollectionPage);
    await fireEvent.click(await screen.findByRole("link", { name: "Settings" }));
    for (const name of ["Setup", "Content"]) {
      expect(await screen.findByRole("button", { name })).toHaveAttribute("aria-expanded", "true");
    }
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Settings" })).toHaveAttribute(
        "aria-expanded",
        "true",
      ),
    );
    expect(screen.getByRole("region", { name: "Collection settings" })).toHaveFocus();
  });

  it("saves a collection only once it names a group", async () => {
    mockPage();
    await createPage();
    await onlyLibrary(screen, "Movies");
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "Draft" } });
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Choose a group");
    await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
      target: { value: "Brand new" },
    });
    expect(save).toBeEnabled();
  });

  it("saves a new collection on Enter, without opening Sync", async () => {
    const { calls } = mockPage();
    await createPage();
    await onlyLibrary(screen, "Movies");
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "Draft" } });
    await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
      target: { value: "Films" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await fireEvent.submit(screen.getByRole("form", { name: "Configure collection" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.init.method === "POST" && call.url.split("?", 1)[0] === "/api/collections",
        ),
      ).toBe(true),
    );
    expect(uiState.openPopup).toBeNull();
  });

  it("creates a smart collection combining a Radarr tag with an unplayed condition", async () => {
    const { calls } = mockPage({ "/api/collections/tags/radarr": [] });
    await createPage();
    await onlyLibrary(screen, "Movies");
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "Requests" } });
    await fireEvent.click(screen.getByLabelText("Smart"));
    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await chooseOption(screen.getByLabelText("Criteria condition 1 field"), "Radarr tags");
    await fireEvent.change(screen.getByLabelText("Criteria condition 1 tags"), {
      target: { value: "request" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await chooseOption(screen.getByLabelText("Criteria condition 2 field"), "Unplayed");
    await chooseOption(screen.getByLabelText("Criteria condition 2 value"), "false");
    await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
      target: { value: "Films" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.init.method === "POST" && call.url.split("?", 1)[0] === "/api/collections",
        ),
      ).toBe(true),
    );
    expect(postedBody(calls, "/api/collections").rule).toMatchObject({
      smart: true,
      libraries: [
        {
          criteria: {
            mode: "all",
            conditions: [
              { kind: "source", operator: "is", source: { type: "radarr_tag", tags: ["request"] } },
              { kind: "field", field: "unplayed", operator: "is", value: false },
            ],
          },
        },
      ],
    });
  });

  it("creates a set split by a dimension into a group that keeps its other defaults", async () => {
    const { calls } = mockPage({
      "/api/collection-groups/Decades": ({ init }: { init: RequestInit }) =>
        Response.json(
          init.method === "PUT" ? JSON.parse(String(init.body)) : { visible_home: true },
        ),
      "/api/collections/sets/preview": [
        {
          value: "1990",
          title: "1990s",
          member_count: 2,
          below_minimum: false,
          collection_id: null,
        },
      ],
    });
    await createPage();
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await onlyLibrary(setup, "Other movies");
    await fireEvent.click(setup.getByLabelText("One per value"));
    // Split by fills in the group, the title and the defaults its collections start with.
    await chooseOption(setup.getByLabelText("Split by"), "TMDB franchises");
    const group = setup.getByRole("combobox", { name: /^Group/ });
    expect(group).toHaveValue("TMDB franchises");
    await chooseOption(setup.getByLabelText("Split by"), "Decades");
    expect(group).toHaveValue("Decades");
    const set = within(screen.getByRole("region", { name: "Collection content" }));
    expect(set.queryByLabelText("Split by")).toBeNull();
    await fireEvent.click(set.getByRole("button", { name: "Preview collections" }));
    expect(await set.findByText("1990s")).toBeInTheDocument();
    // The preview answers the set as it was previewed, so an edit hides it.
    const template = screen.getByLabelText(/^Title template/);
    await fireEvent.input(template, { target: { value: "The {value}s" } });
    expect(set.queryByText("1990s")).toBeNull();
    await fireEvent.input(template, { target: { value: "{value}s" } });
    expect(set.getByText("1990s")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Save and Sync" }));

    await waitFor(() => expect(sidebarGroup()).toBe("Decades"));
    expect(postedBody(calls, "/api/collection-groups/Decades")).toMatchObject({
      visible_home: true,
      generator: {
        dimension: "decade",
        library_ids: ["other"],
        title_format: "{value}s",
        strip_prefix: "",
      },
    });
    expect(
      calls.some((call) => call.init.method === "PUT" && call.url.includes("new_set=true")),
    ).toBe(true);
    await waitFor(() => expect(uiState.openPopup).toBe("operations"));
    expect(syncSelection.collections.groups).toEqual(["Decades"]);
    uiState.closePopup();
  });

  it("refuses a group that already is a set, and warns of another set splitting alike", async () => {
    mockPage({
      "/api/collection-groups": [
        { name: "Decades", set: { dimension: "decade", library_ids: ["other"] } },
        { name: "Genres", set: { dimension: "genre", library_ids: ["other"] } },
      ],
    });
    await createPage();
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await onlyLibrary(setup, "Other movies");
    await fireEvent.click(setup.getByLabelText("One per value"));
    await chooseOption(setup.getByLabelText("Split by"), "Decades");

    expect(await setup.findByText('"Decades" already is a set')).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save and Sync" })).toBeDisabled();

    await fireEvent.input(setup.getByRole("combobox", { name: /^Group/ }), {
      target: { value: "Film decades" },
    });
    expect(await setup.findByText('"Decades" already splits by decades')).toBeInTheDocument();
    expect(setup.queryByText(/"Genres" already splits/)).toBeNull();
    expect(screen.getByRole("button", { name: "Save and Sync" })).toBeEnabled();
  });

  it("offers an unmanaged collection only adoption, with the group it joins", async () => {
    const imported = { ...detail, kind: "smart" as const, managed: false, rule: null };
    const { calls } = mockPage({
      "/api/collections/12": imported,
      "/api/collections/12/adopt": { ...detail, collection_group: "Franchises" },
    });
    settingsState.load(
      appSettings({
        media_servers: mediaServers("plex"),
        collections_supported: true,
      }),
    );
    goToCollectionView(imported, "configure");
    renderWithQueryClient(CollectionPage);
    const adopt = await screen.findByRole("button", { name: "Adopt" });
    // Every collection Overture manages joins a group.
    expect(adopt).toBeDisabled();
    for (const name of ["Collection setup", "Collection content", "Collection settings"]) {
      expect(screen.queryByRole("region", { name })).toBeNull();
    }
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Delete collection" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Orphan collection" })).toBeNull();
    expect(screen.queryByRole("tab", { name: /Art/ })).toBeNull();

    await chooseOption(screen.getByLabelText("Group"), "Franchises");
    expect(adopt).toBeEnabled();
    await fireEvent.click(adopt);
    await waitFor(() =>
      expect(postedBody(calls, "/api/collections/12/adopt")).toEqual({
        group: "Franchises",
      }),
    );
  });

  it.each(["jellyfin", "emby"] as const)(
    "offers %s only the evaluation, fields and orders it supports",
    async (server) => {
      settingsState.load(
        appSettings({ media_servers: mediaServers(server), collections_supported: true }),
      );
      mockPage({
        "/api/collections/capabilities": collectionCapabilities({
          server_types: [server],
          smart: false,
          visibility: false,
          orders: ["release.asc", "title.asc"],
          smart_orders: [],
          fields: collectionCapabilities().fields.filter((field) => field.field !== "unplayed"),
        }),
      });
      await createPage();
      await screen.findByRole("button", { name: "Condition" });
      expect(screen.queryByRole("radiogroup", { name: "Collection type" })).toBeNull();
      await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
      const field = screen.getByLabelText("Criteria condition 1 field");
      await fireEvent.click(field);
      expect(screen.queryByRole("option", { name: "Unplayed" })).toBeNull();
      expect(screen.queryByRole("option", { name: "HDR" })).toBeNull();
      await fireEvent.keyDown(field, { key: "Escape" });
      await fireEvent.click(screen.getByRole("button", { name: "Settings" }));
      const sort = within(
        screen.getByRole("region", { name: "Collection settings" }),
      ).getByLabelText("Sort");
      await fireEvent.click(sort);
      expect(
        within(screen.getByRole("listbox"))
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["Default", "Release date (oldest first)", "Title (A to Z)"]);
      expect(screen.queryByLabelText("Collection mode")).toBeNull();
    },
  );

  it("gives each library its own criteria, in one collection", async () => {
    const { calls } = mockPage();
    await createPage();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Other movies" }));
    expect(screen.getByText(/each gets its own, kept alike/)).toBeInTheDocument();
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "Attenborough" } });
    await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
      target: { value: "Films" },
    });
    const boxes = screen.getAllByRole("button", { name: "Condition" });
    await fireEvent.click(boxes[1]!);
    await chooseOption(screen.getByLabelText("Other movies criteria condition 1 field"), "Year");
    await fireEvent.input(screen.getByLabelText("Other movies criteria condition 1 value"), {
      target: { value: "1990" },
    });
    await fireEvent.click(boxes[0]!);
    await chooseOption(screen.getByLabelText("Movies criteria condition 1 field"), "Year");
    await fireEvent.input(screen.getByLabelText("Movies criteria condition 1 value"), {
      target: { value: "2000" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(route.pathname).toBe("/collections/12-saga"));
    const { rule } = postedBody(calls, "/api/collections?to_server=false");
    expect(rule.libraries).toMatchObject([
      { library_id: "movies", criteria: { conditions: [{ value: 2000 }] } },
      { library_id: "other", criteria: { conditions: [{ value: 1990 }] } },
    ]);
  });

  it("says one collection holds every library where the server allows it", async () => {
    mockPage({
      "/api/collections/capabilities": collectionCapabilities({ spans_libraries: true }),
    });
    await createPage();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Other movies" }));
    expect(
      await screen.findByText("One collection on the server holds them all."),
    ).toBeInTheDocument();
  });

  it("suggests the kind the criteria suit as they are edited, and switches to it", async () => {
    mockPage({
      "/api/collections/recommend-kind": {
        kind: "smart",
        reason: "Plex filters every condition natively.",
      },
    });
    await createPage();
    await onlyLibrary(screen, "Movies");
    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await chooseOption(screen.getByLabelText("Criteria condition 1 field"), "Year");

    // No preview is needed: the advice follows the criteria.
    const title = await screen.findByText("A smart collection suits these criteria");
    const suggestion = title.closest<HTMLElement>('[role="status"]')!;
    expect(suggestion).toHaveTextContent("Plex filters every condition natively.");
    await fireEvent.click(within(suggestion).getByRole("button", { name: "Switch to smart" }));
    expect(screen.getByLabelText("Smart")).toBeChecked();
    expect(screen.queryByText("A smart collection suits these criteria")).toBeNull();
  });

  it("previews members", async () => {
    const { calls } = mockPage({
      "/api/collections/preview": {
        libraries: [{ library_id: "movies", member_count: 2, members: ["First", "Second"] }],
      },
    });
    await createPage();
    await onlyLibrary(screen, "Movies");
    await fireEvent.input(screen.getByLabelText("Title"), { target: { value: "Nineties" } });
    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await chooseOption(screen.getByLabelText("Criteria condition 1 field"), "Year");
    await fireEvent.click(screen.getByRole("button", { name: "Preview members" }));
    expect(await screen.findByText("2 members: First, Second")).toBeInTheDocument();
    expect(postedBody(calls, "/api/collections/preview")).toMatchObject({
      rule: { libraries: [{ library_id: "movies" }] },
    });
  });

  it("opens with only Setup and Content expanded, however it was left", async () => {
    mockPage();
    await createPage();
    const expanded = () =>
      screen
        .getAllByRole("button", { expanded: true })
        .map(
          (button) =>
            document.getElementById(button.getAttribute("aria-labelledby") ?? "")?.textContent,
        );
    expect(expanded()).toEqual(["Setup", "Content"]);

    await fireEvent.click(screen.getByRole("button", { name: "Settings", expanded: false }));
    expect(expanded()).toEqual(["Setup", "Content", "Settings"]);

    cleanup();
    renderWithQueryClient(CollectionPage);
    await screen.findByRole("checkbox", { name: "Movies" });
    expect(expanded()).toEqual(["Setup", "Content"]);
  });

  it("keeps an unmanaged collection as it is, and says why, when adopting it fails", async () => {
    const imported = { ...detail, managed: false, rule: null };
    mockPage({
      "/api/collections/12": imported,
      "/api/collections/12/adopt": () => Response.json({ detail: "Plex is away" }, { status: 400 }),
    });
    goToCollectionView(imported, "configure");
    renderWithQueryClient(CollectionPage);
    await screen.findByRole("button", { name: "Adopt" });
    await chooseOption(screen.getByLabelText("Group"), "Franchises");

    await fireEvent.click(screen.getByRole("button", { name: "Adopt" }));

    expect(await screen.findByText("Plex is away")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Adopt" })).toBeEnabled();
  });

  it("chooses every library at once, and opens the set holding a taken group", async () => {
    mockPage({
      "/api/collection-groups": [
        { name: "Decades", set: { dimension: "decade", library_ids: ["other"] } },
      ],
    });
    await createPage();
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    // Movies is chosen already, so only the other library changes.
    await fireEvent.click(setup.getByRole("checkbox", { name: "Select all libraries" }));
    expect(setup.getByRole("checkbox", { name: "Movies" })).toBeChecked();
    expect(setup.getByRole("checkbox", { name: "Other movies" })).toBeChecked();
    await fireEvent.click(setup.getByLabelText("One per value"));
    expect(await setup.findByText('"Decades" already is a set')).toBeInTheDocument();

    await fireEvent.click(setup.getByRole("button", { name: "Open group" }));

    await waitFor(() => expect(sidebarGroup()).toBe("Decades"));
  });

  it("warns of a reserved group without offering to open it", async () => {
    mockPage();
    await createPage();
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await fireEvent.click(setup.getByLabelText("One per value"));
    await fireEvent.input(setup.getByRole("combobox", { name: /^Group/ }), {
      target: { value: "Unmanaged" },
    });
    expect(await setup.findByText('"Unmanaged" is reserved')).toBeInTheDocument();
    expect(setup.queryByRole("button", { name: "Open group" })).toBeNull();
  });

  it("lists presets without a category as other, leaving out one that cannot be read", async () => {
    const single = {
      ...SEASONAL,
      id: "single",
      preset: null,
      file: { ...SEASONAL.file!, groups: [] },
    };
    mockPage({
      "/api/collections/presets": {
        generated_at: null,
        presets: [{ ...SEASONAL, id: "broken", file: null }, single],
        error: "OvertureDB could not be reached",
      },
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    expect(await setup.findByText("OvertureDB could not be reached")).toBeInTheDocument();
    // Cancelling the file choice leaves the presets as they are.
    await fireEvent.change(setup.getByLabelText("Load file"), { target: { files: [] } });
    await fireEvent.click(setup.getByLabelText("Presets"));
    const listbox = within(await screen.findByRole("listbox"));
    expect(listbox.getByText("Other")).toBeInTheDocument();
    expect(listbox.getAllByRole("option").map((option) => option.textContent.trim())).toEqual([
      "Christmas",
    ]);
  });

  it("clears dates, a limit and the franchise it was given", async () => {
    const { calls } = mockPage({
      "/api/collections/12": {
        ...detail,
        tmdb_collection_id: 10,
        rule: {
          ...detail.rule!,
          limit: 5,
          active_start_mmdd: "12-01",
          active_end_mmdd: "12-26",
        },
      },
      "/api/tmdb/collections/10": { id: 10, title: "Saga Collection" },
    });
    goToCollectionView(detail, "configure");
    await expect.poll(() => route.pathname).toContain("12-saga");
    renderWithQueryClient(CollectionPage);
    await screen.findByRole("heading", { name: "Saga" });
    for (const name of ["Settings", "Active dates"]) {
      const section = await screen.findByRole("button", { name });
      if (section.ariaExpanded !== "true") await fireEvent.click(section);
    }
    await fireEvent.input(await screen.findByLabelText("Active from (MM-DD)"), {
      target: { value: "" },
    });
    await fireEvent.input(screen.getByLabelText("Active until (MM-DD)"), { target: { value: "" } });
    await fireEvent.input(screen.getByLabelText("Limit"), { target: { value: "" } });
    await chooseOption(screen.getByLabelText("When inactive"), "Keep on server");
    await fireEvent.input(screen.getByLabelText("Collection TMDB franchise ID"), {
      target: { value: "" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(calls.some((call) => call.init.method === "PUT")).toBe(true));
    const saved = JSON.stringify(
      calls.filter((call) => call.init.method === "PUT").map((call) => call.init.body),
    );
    expect(saved).not.toContain("12-01");
    expect(saved).not.toContain("12-26");
  });

  it("adds the presets still offered when the gallery has dropped one picked", async () => {
    const { calls } = mockPage({
      "/api/collections/presets": { generated_at: null, presets: [SEASONAL], error: null },
      "/api/collection-groups/Holidays": { minimum_items: 2 },
      "/api/collections/12/art/poster": { status: "ok" },
    });
    await navigate("/collections/new");
    renderWithQueryClient(CollectionPage);
    const setup = within(screen.getByRole("region", { name: "Collection setup" }));
    await fireEvent.click(await setup.findByLabelText("Presets"));
    const listbox = within(await screen.findByRole("listbox"));
    await fireEvent.click(await listbox.findByRole("option", { name: /^Christmas/ }));
    await fireEvent.click(listbox.getByRole("option", { name: /^Decades/ }));
    queryClient.setQueryData(listCollectionPresetsOptions().queryKey, {
      generated_at: null,
      presets: [{ ...SEASONAL, file: { ...SEASONAL.file!, groups: [SEASONAL.file!.groups[0]!] } }],
      error: null,
    });

    await fireEvent.click(await setup.findByRole("button", { name: /^Add/ }));

    await waitFor(() =>
      expect(postedBody(calls, "/api/collections")).toMatchObject({ title: "Christmas" }),
    );
    expect(calls.some((call) => call.url.includes("/collection-groups/Decades"))).toBe(false);
  });

  it("loads a collection again once its preset's changes are taken", async () => {
    const use = {
      preset_id: "holidays",
      preset_title: "Holidays",
      item: "Saga",
      collection_id: 12,
      group: null,
      changes: ["criteria"],
      gone: false,
    };
    const { calls } = mockPage({
      "/api/collections/presets/uses": { uses: [use], error: null },
      "/api/collections/presets/uses/review": { ...use, changes: [] },
    });
    goToCollectionView(detail, "configure");
    await expect.poll(() => route.pathname).toContain("12-saga");
    renderWithQueryClient(CollectionPage);
    const reads = () => calls.filter((call) => call.url.startsWith("/api/collections/12")).length;
    const take = await screen.findByRole("button", { name: "Take changes" });
    const before = reads();
    await fireEvent.click(take);
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
  });

  it("saves nothing on Enter while the collection lacks something", async () => {
    const { calls } = mockPage();
    await createPage();
    await fireEvent.submit(screen.getByRole("form", { name: "Configure collection" }));
    expect(
      calls.some((call) => call.init.method === "POST" && call.url === "/api/collections"),
    ).toBe(false);
  });
});
