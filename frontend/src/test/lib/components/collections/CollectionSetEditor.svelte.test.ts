import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import { DEFAULT_GROUP_POLICY } from "../../../../generated/settings";
import type {
  CollectionGeneratorOutput,
  FilterGroupOutput,
  LibrarySectionRead,
} from "../../../../generated/rest/types.gen";
import CollectionSetEditor from "../../../../lib/components/collections/CollectionSetEditor.svelte";
import { CollectionGroupForm } from "../../../../lib/features/collections/collectionGroupForm.svelte";
import { customValue } from "../../../../lib/features/collections/collectionFormShared.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import {
  appSettings,
  collectionCapabilities,
  collectionGenerator,
  dimension,
} from "../../../helpers/fixtures";
import { construct, renderWithQueryClient } from "../../../helpers/render";

const movies: LibrarySectionRead = {
  id: "movies",
  title: "Movies",
  media_type: "movie",
  server_id: 1,
  count: 1,
};
const unoffered: FilterGroupOutput = {
  mode: "all",
  conditions: [{ kind: "field", field: "plays", operator: "is", value: 1 }],
  groups: [],
};

const basics = {
  "/api/collections/defaults": {},
  "/api/collections/capabilities": collectionCapabilities(),
};

/** The editor over *generator*, as the form of its group holds it once its options load. */
async function edit(
  generator: Partial<CollectionGeneratorOutput>,
  { libraries = [movies], name = "Decades" } = {},
) {
  const form = construct(
    () =>
      new CollectionGroupForm(
        () => libraries,
        () => [],
      ),
  );
  form.reset({
    ...DEFAULT_GROUP_POLICY,
    generator: collectionGenerator({ library_ids: ["movies"], ...generator }),
  });
  await expect.poll(() => form.capabilities).toBeDefined();
  renderWithQueryClient(CollectionSetEditor, { form, name, libraries });
  return form;
}

const entry = {
  library_id: "movies",
  value: "1990",
  title: "1990s",
  member_count: 3,
  below_minimum: false,
  title_taken_by: null,
  collection_id: null,
};

describe("CollectionSetEditor", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings());
    mockFetchRoutes(basics);
  });

  it("narrows the values a set makes collections for, and trims their names", async () => {
    const form = await edit({});
    const top = screen.getByLabelText("Most common only");
    await fireEvent.input(top, { target: { value: "25" } });
    expect(form.generator?.top).toBe(25);
    await fireEvent.input(top, { target: { value: "" } });
    await fireEvent.change(screen.getByLabelText("Only these values"), {
      target: { value: "1990, 2000" },
    });
    await fireEvent.change(screen.getByLabelText("Skip these values"), {
      target: { value: "1980" },
    });
    await fireEvent.input(screen.getByLabelText("Remove from names"), {
      target: { value: "The" },
    });
    await fireEvent.input(screen.getByLabelText("Trailing text to remove"), {
      target: { value: "Collection" },
    });
    expect(form.generator).toMatchObject({
      top: null,
      include: ["1990", "2000"],
      exclude: ["1980"],
      strip_prefix: "The",
      strip_suffix: "Collection",
    });
  });

  it("names the first of its libraries, as they are listed, in what criteria cannot test", async () => {
    const more = { ...movies, id: "more", title: "More" };
    await edit(
      { library_ids: ["more", "movies"], criteria: unoffered },
      { libraries: [movies, more] },
    );
    expect(screen.getByText(/cannot be tested for Movies on Plex/)).toBeInTheDocument();

    await edit({ library_ids: [], criteria: unoffered });
    expect(screen.getByText(/cannot be tested for these libraries/)).toBeInTheDocument();
  });

  it("makes a custom collection of either media type, or neither", async () => {
    const shows: LibrarySectionRead = { ...movies, id: "shows", media_type: "show" };
    const form = await edit(
      {
        library_ids: ["movies", "shows"],
        dimension: "custom",
        custom_values: [customValue([])],
      },
      { libraries: [movies, shows] },
    );
    const made = () => Object.keys(form.generator!.custom_values[0]!.criteria);
    for (const titles of ["movies", "shows"]) {
      await fireEvent.click(
        screen.getByRole("checkbox", { name: `Makes a collection of ${titles}` }),
      );
    }
    expect(made()).toEqual(["movie", "show"]);
    await fireEvent.click(screen.getByRole("checkbox", { name: "Makes a collection of shows" }));
    expect(made()).toEqual(["movie"]);
    await fireEvent.click(screen.getByRole("checkbox", { name: "Makes a collection of movies" }));
    expect(made()).toEqual([]);
  });

  it("names each custom collection's library in what its criteria cannot test", async () => {
    const shows: LibrarySectionRead = {
      ...movies,
      id: "shows",
      title: "Shows",
      media_type: "show",
    };
    await edit(
      {
        library_ids: ["movies", "shows"],
        dimension: "custom",
        custom_values: [{ name: "A", criteria: { show: unoffered } }],
      },
      { libraries: [movies, shows] },
    );
    expect(screen.getByText(/cannot be tested for Shows on Plex/)).toBeInTheDocument();
  });

  it("previews which collections are new, kept, too small or taken", async () => {
    let entries: unknown[] = [
      entry,
      { ...entry, value: "1980", title: "1980s", collection_id: 4 },
      { ...entry, value: "1970", title: "1970s", below_minimum: true },
      { ...entry, value: "1960", title: "1960s", title_taken_by: 8, library_id: "gone" },
    ];
    const { calls } = mockFetchRoutes({
      ...basics,
      "/api/collections/sets/preview": () => Response.json(entries),
    });
    await edit({ library_ids: ["movies", "gone"] }, { name: " " });
    const run = screen.getByRole("button", { name: "Preview collections" });
    await fireEvent.click(run);

    expect(await screen.findByText("3 titles, new")).toBeInTheDocument();
    for (const state of ["exists", "below minimum", "title taken"]) {
      expect(screen.getByText(`3 titles, ${state}`)).toBeInTheDocument();
    }
    expect(screen.getByText("2 collections, 1 below the minimum.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent('already titled "1960s"');
    expect(screen.getByText(/\(gone\)/)).toBeInTheDocument();
    expect(JSON.parse(String(calls.at(-1)?.init.body))).toMatchObject({ group: null });

    entries = entries.map((each) => ({ ...(each as object), title_taken_by: 8 }));
    await waitFor(() => expect(run).toBeEnabled());
    await fireEvent.click(run);
    expect(await screen.findByText(/4 titles are already taken/)).toBeInTheDocument();
  });

  it("says why a set could not be previewed", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections/sets/preview": () =>
        Response.json({ detail: "Plex is away" }, { status: 502 }),
    });
    await edit({});
    await fireEvent.click(screen.getByRole("button", { name: "Preview collections" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Plex is away");
  });

  it("renames or merges values, and lists a custom set's own", async () => {
    const form = await edit({});
    await fireEvent.click(screen.getByRole("button", { name: "Add alias" }));
    await fireEvent.change(screen.getByLabelText("Alias 1 values"), {
      target: { value: "1990, 2000" },
    });
    await fireEvent.input(screen.getByLabelText("Alias 1 title"), {
      target: { value: "Turn of the century" },
    });
    expect(form.generator?.aliases).toEqual([
      { values: ["1990", "2000"], name: "Turn of the century" },
    ]);
    await fireEvent.click(screen.getByRole("button", { name: "Remove" }));
    expect(form.generator?.aliases).toEqual([]);

    form.chooseDimension(dimension({ dimension: "custom", label: "Custom" }));
    await fireEvent.click(await screen.findByRole("button", { name: "Add collection" }));
    await fireEvent.input(screen.getByLabelText("Collection 2 name"), { target: { value: "B" } });
    // A value makes a collection of each media type it names, with criteria of its own.
    expect(
      screen.getByRole("group", { name: "Collection 2 criteria for movies" }),
    ).toBeInTheDocument();
    await fireEvent.click(screen.getAllByRole("button", { name: "Remove" })[0]!);
    expect(form.generator?.custom_values.map((value) => value.name)).toEqual(["B"]);
  });
});
