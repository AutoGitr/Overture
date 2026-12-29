import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import CollectionPage from "../../../../lib/router/pages/CollectionPage.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { goToCollection, navigate, route, sidebarGroup } from "../../../../lib/router/routes";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes, sent } from "../../../helpers/fetch";
import {
  addedCollection,
  appSettings,
  collectionCapabilities,
  collectionDetail,
  collectionGenerator,
  holidayPreset,
  mediaSummary as mediaItem,
  mediaServers,
} from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";
import { listCollectionPresetsOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import type { AddedCollection, PresetItem } from "../../../../generated/rest/types.gen";
import { DEFAULT_GROUP_POLICY } from "../../../../generated/settings";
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

const DECADES = addedCollection({ name: "Decades", group: "Decades", collection_id: null });

/** What creating collections and sets answers; reading the collections gives none. */
function creation(...items: AddedCollection[]) {
  return ({ init }: { init: RequestInit }) =>
    Response.json(init.method === "POST" ? { items } : []);
}

function mockPage(overrides: Record<string, unknown> = {}) {
  return mockFetchRoutes({
    "/api/library/libraries": libraries,
    "/api/library/items": { items: [member] },
    "/api/collection-groups": [{ name: "Franchises", set: null }],
    "/api/collections/defaults": {
      minimum_items: 1,
      sort_title_format: "01_{title}",
      summary_format: "From {group}",
    },
    "/api/collections/capabilities": collectionCapabilities(),
    "/api/collections/12": detail,
    "/api/collections": ({ init }: { init: RequestInit }) =>
      Response.json(init.method === "POST" ? { items: [addedCollection()] } : []),
    "/api/collections/presets": { generated_at: null, presets: [], error: null },
    ...overrides,
  });
}

async function createPage() {
  await navigate("/collections/new");
  renderWithQueryClient(CollectionPage);
  await fireEvent.click(await screen.findByRole("checkbox", { name: "Movies" }));
}

/** Open the form of a new collection; returns its Setup. */
async function openNew() {
  await navigate("/collections/new");
  renderWithQueryClient(CollectionPage);
  return within(screen.getByRole("region", { name: "Collection setup" }));
}

async function fillIn(title: string) {
  await fireEvent.input(screen.getByLabelText("Title"), { target: { value: title } });
  await fireEvent.input(screen.getByRole("combobox", { name: "Group" }), {
    target: { value: "Films" },
  });
}

const SEASONAL = holidayPreset();
const [DECADES_ITEM, CHRISTMAS_ITEM] = SEASONAL.items as [PresetItem, PresetItem];

const GALLERY = { generated_at: null, presets: [SEASONAL], error: null };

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
    settingsState.load(appSettings());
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
      "/api/collections/presets": () => Response.json(GALLERY),
    });
    const setup = await openNew();
    await chooseOption(await setup.findByLabelText("Presets"), /^Decades/);
    expect(setup.getByLabelText("Presets")).toHaveTextContent("Decades");

    await queryClient.refetchQueries();

    expect(setup.getByLabelText("Presets")).toHaveTextContent("Decades");
  });

  it("fills a set from a preset, and saves it with what was changed", async () => {
    const { calls } = mockPage({
      "/api/collections/presets": GALLERY,
      "/api/collections": creation(DECADES),
    });
    const setup = await openNew();
    // Presets come first, grouped by category, then what to create.
    const labels = setup.getAllByText(/^(Presets|Create)$/).map((label) => label.textContent);
    expect(labels).toEqual(["Presets", "Create"]);
    await chooseOption(await setup.findByLabelText("Presets"), /^Decades/);

    expect(setup.getByLabelText("One per value")).toBeChecked();
    expect(setup.getByRole("combobox", { name: /^Group/ })).toHaveValue("Decades");
    const boxes = within(setup.getByRole("group", { name: "Libraries" }));
    expect(boxes.getAllByRole("checkbox", { name: /ovies/, checked: true })).toHaveLength(2);
    expect(setup.getByText("Set TMDB_READ_ACCESS_TOKEN to use TMDB")).toBeInTheDocument();
    await onlyLibrary(setup, "Movies");
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sidebarGroup()).toBe("Decades"));
    const { addition } = DECADES_ITEM;
    expect(sent(calls, "/api/collections")).toEqual({
      items: [
        {
          ...addition,
          policy: {
            ...DEFAULT_GROUP_POLICY,
            minimum_items: 3,
            generator: collectionGenerator({ library_ids: ["movies"] }),
          },
        },
      ],
    });
  });

  it("fills a collection from a preset, and saves it with its group's defaults and art", async () => {
    const { calls } = mockPage({ "/api/collections/presets": GALLERY });
    const setup = await openNew();
    await chooseOption(await setup.findByLabelText("Presets"), /^Christmas/);

    expect(setup.getByLabelText("Title")).toHaveValue("Christmas");
    expect(setup.getByText(/Saving gives the group "Holidays"/)).toBeInTheDocument();
    await fireEvent.input(setup.getByLabelText("Title"), { target: { value: "Yule" } });
    await fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await expect.poll(() => route.pathname).toContain("12-saga");
    expect(sent(calls, "/api/collections")).toEqual({
      items: [{ ...CHRISTMAS_ITEM.addition, title: "Yule" }],
    });
  });

  it("adds several presets at once, each as it is", async () => {
    const { calls } = mockPage({
      "/api/collections/presets": GALLERY,
      "/api/collections": creation(
        DECADES,
        addedCollection({ name: "Christmas", group: "Holidays" }),
      ),
    });
    const setup = await openNew();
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

    await expect.poll(() => route.pathname).toBe("/collections");
    expect(sent(calls, "/api/collections")).toEqual({
      items: [DECADES_ITEM.addition, CHRISTMAS_ITEM.addition],
    });
  });

  it("names every preset that failed beside what it added", async () => {
    mockPage({
      "/api/collections/presets": GALLERY,
      "/api/collections": creation(
        { ...DECADES, error: "That group is a set" },
        addedCollection({ name: "Christmas", art_error: "poster: The image is gone" }),
      ),
    });
    const setup = await openNew();
    await fireEvent.click(await setup.findByLabelText("Presets"));
    const listbox = within(await screen.findByRole("listbox"));
    await fireEvent.click(await listbox.findByRole("option", { name: /^Decades/ }));
    await fireEvent.click(listbox.getByRole("option", { name: /^Christmas/ }));
    await fireEvent.click(setup.getByRole("button", { name: "Add 2" }));

    expect(
      await screen.findByText(
        "Added 1 preset collection or set. Sync to put them on the server. 2 failed: " +
          "Decades: That group is a set; " +
          "Christmas: saved, but not its art: poster: The image is gone",
      ),
    ).toBeInTheDocument();
  });

  it("lists a preset this install has no library for, but does not offer it", async () => {
    mockPage({
      "/api/collections/presets": {
        ...GALLERY,
        presets: [
          {
            ...SEASONAL,
            items: [CHRISTMAS_ITEM, { kind: "collection", name: "Sitcoms", addition: null }],
          },
        ],
      },
    });
    const setup = await openNew();
    await fireEvent.click(await setup.findByLabelText("Presets"));
    const option = await screen.findByRole("option", { name: /^Sitcoms/ });
    expect(option).toHaveTextContent("No library for it");
    expect(option).toHaveAttribute("aria-disabled", "true");
    await fireEvent.click(option);
    await fireEvent.click(screen.getByRole("option", { name: /^Christmas/ }));
    // Only the one that can be chosen is, so it fills the form.
    expect(setup.getByLabelText("Title")).toHaveValue("Christmas");
  });

  it("offers a loaded file's collections and sets beside the presets", async () => {
    const { calls } = mockPage({
      "/api/collections/presets/file": { ...SEASONAL, id: "file", preset: null, setup: [] },
    });
    const setup = await openNew();
    const file = new File([JSON.stringify({ preset_version: 1 })], "export.json", {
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

  it("opens a section from any view", async () => {
    mockPage();
    goToCollection(detail, "poster");
    renderWithQueryClient(CollectionPage);
    await fireEvent.click(await screen.findByRole("link", { name: "Settings" }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Settings" })).toHaveAttribute(
        "aria-expanded",
        "true",
      ),
    );
    expect(screen.getByRole("region", { name: "Collection settings" })).toHaveFocus();
  });

  it.each([
    ["plex", 1],
    ["jellyfin", 0],
  ] as const)(
    "offers a set on %s a separator only where one can be kept",
    async (server, count) => {
      settingsState.load(appSettings({ media_servers: mediaServers(server) }));
      mockPage();
      await createPage();
      await fireEvent.click(screen.getByLabelText("One per value"));
      expect(screen.queryAllByRole("checkbox", { name: "Separator", hidden: true })).toHaveLength(
        count,
      );
    },
  );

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
    await fillIn("Draft");
    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await fireEvent.submit(screen.getByRole("form", { name: "Configure collection" }));
    await waitFor(() => expect(sent(calls, "/api/collections")).toBeDefined());
    expect(uiState.openPopup).toBeNull();
  });

  it("creates a smart collection combining a Radarr tag with an unplayed condition", async () => {
    const { calls } = mockPage({ "/api/collections/arr-tags": [] });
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
    await waitFor(() => expect(sent(calls, "/api/collections")).toBeDefined());
    expect(sent(calls, "/api/collections").items[0].rule).toMatchObject({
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

  it("creates a set split by a dimension into the group it names", async () => {
    const { calls } = mockPage({
      "/api/collections": creation(DECADES),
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
    expect(sent(calls, "/api/collections").items).toMatchObject([
      {
        kind: "set",
        group: "Decades",
        policy: {
          generator: {
            dimension: "decade",
            library_ids: ["other"],
            title_format: "{value}s",
            strip_prefix: "",
          },
        },
      },
    ]);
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
      }),
    );
    goToCollection(imported);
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
      expect(sent(calls, "/api/collections/12/adopt")).toEqual({
        group: "Franchises",
      }),
    );
  });

  it.each(["jellyfin", "emby"] as const)(
    "offers %s only the evaluation, fields and orders it supports",
    async (server) => {
      settingsState.load(appSettings({ media_servers: mediaServers(server) }));
      mockPage({
        "/api/collections/capabilities": collectionCapabilities({
          server_types: [server],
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
    await fillIn("Attenborough");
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
    const { rule } = sent(calls, "/api/collections").items[0];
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
    expect(sent(calls, "/api/collections/preview")).toMatchObject({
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
    goToCollection(imported);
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

  it("lists presets without a category as other", async () => {
    const single = {
      ...SEASONAL,
      id: "single",
      preset: null,
      items: [CHRISTMAS_ITEM],
    };
    mockPage({
      "/api/collections/presets": {
        generated_at: null,
        presets: [single],
        error: "OvertureDB could not be reached",
      },
    });
    const setup = await openNew();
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
    goToCollection(detail);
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
      "/api/collections/presets": GALLERY,
    });
    const setup = await openNew();
    await fireEvent.click(await setup.findByLabelText("Presets"));
    const listbox = within(await screen.findByRole("listbox"));
    await fireEvent.click(await listbox.findByRole("option", { name: /^Christmas/ }));
    await fireEvent.click(listbox.getByRole("option", { name: /^Decades/ }));
    queryClient.setQueryData(listCollectionPresetsOptions().queryKey, {
      generated_at: null,
      presets: [{ ...SEASONAL, items: [CHRISTMAS_ITEM] }],
      error: null,
    });

    await fireEvent.click(await setup.findByRole("button", { name: /^Add/ }));

    await waitFor(() =>
      expect(sent(calls, "/api/collections")).toEqual({ items: [CHRISTMAS_ITEM.addition] }),
    );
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
    goToCollection(detail);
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
