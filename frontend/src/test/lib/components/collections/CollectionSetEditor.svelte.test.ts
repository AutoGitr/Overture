import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { FilterGroupOutput, LibrarySectionRead } from "../../../../generated/rest/types.gen";
import CollectionSetEditor from "../../../../lib/components/collections/CollectionSetEditor.svelte";
import {
  customValue,
  defaultGenerator,
} from "../../../../lib/features/collections/collectionFormShared.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { appSettings, collectionCapabilities, mediaServers } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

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

type Props = Parameters<typeof renderWithQueryClient>[1];

function edit(generator: ReturnType<typeof defaultGenerator>, overrides: Props = {}) {
  renderWithQueryClient(CollectionSetEditor, {
    generator: { current: generator },
    libraryIds: ["movies"],
    libraries: [movies],
    capabilities: collectionCapabilities(),
    capabilitiesFor: () => collectionCapabilities(),
    mediaTypes: ["movie"],
    group: "Decades",
    minimum: null,
    onkindchange: vi.fn(),
    ...overrides,
  });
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
    settingsState.load(appSettings({ media_servers: mediaServers("plex") }));
  });

  it("narrows the values a set makes collections for, and trims their names", async () => {
    const generator = $state(defaultGenerator(["movies"]));
    edit(generator);
    const top = screen.getByLabelText("Most common only");
    await fireEvent.input(top, { target: { value: "25" } });
    expect(generator.top).toBe(25);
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
    expect($state.snapshot(generator)).toMatchObject({
      top: null,
      include: ["1990", "2000"],
      exclude: ["1980"],
      strip_prefix: "The",
      strip_suffix: "Collection",
    });
  });

  it("names the library its criteria test, or that it has none", () => {
    const generator = $state({ ...defaultGenerator(["movies"]), criteria: unoffered });
    edit(generator);
    expect(screen.getByText(/cannot be tested for .*Movies/)).toBeInTheDocument();

    const without = $state({ ...defaultGenerator([]), criteria: structuredClone(unoffered) });
    edit(without, { libraryIds: [], libraries: [], capabilities: undefined });
    expect(screen.getByText(/cannot be tested for these libraries/)).toBeInTheDocument();
  });

  it("makes a custom collection of either media type, or neither", async () => {
    const generator = $state({
      ...defaultGenerator(["movies"]),
      dimension: "custom" as const,
      custom_values: [customValue([])],
    });
    edit(generator, { mediaTypes: ["movie", "show"], capabilitiesFor: () => undefined });
    for (const titles of ["movies", "shows"]) {
      await fireEvent.click(
        screen.getByRole("checkbox", { name: `Makes a collection of ${titles}` }),
      );
    }
    expect(Object.keys(generator.custom_values[0]!.criteria)).toEqual(["movie", "show"]);
    await fireEvent.click(screen.getByRole("checkbox", { name: "Makes a collection of shows" }));
    expect(Object.keys(generator.custom_values[0]!.criteria)).toEqual(["movie"]);
  });

  it("names each custom collection's library in what its criteria cannot test", () => {
    const custom = () => ({
      ...defaultGenerator(["more", "movies"]),
      dimension: "custom" as const,
      custom_values: [{ name: "A", criteria: { movie: structuredClone(unoffered) } }],
    });
    const generator = $state(custom());
    const libraries = [movies, { ...movies, id: "more", title: "More" }];
    edit(generator, { libraries, libraryIds: ["more", "movies"] });
    // The first library, as the libraries are listed.
    expect(screen.getByText(/cannot be tested for .*Movies/)).toBeInTheDocument();

    const without = $state(custom());
    edit(without, { libraries: [], capabilitiesFor: () => undefined });
    expect(screen.getByText(/cannot be tested for these libraries/)).toBeInTheDocument();
  });

  it("previews which collections are new, kept, too small or taken", async () => {
    let entries: unknown[] = [
      entry,
      { ...entry, value: "1980", title: "1980s", collection_id: 4 },
      { ...entry, value: "1970", title: "1970s", below_minimum: true },
      { ...entry, value: "1960", title: "1960s", title_taken_by: 8, library_id: "gone" },
    ];
    const { calls } = mockFetchRoutes({
      "/api/collections/sets/preview": () => Response.json(entries),
      "/api/collection-groups/preview": () => Response.json(entries),
    });
    const generator = $state(defaultGenerator(["movies", "gone"]));
    edit(generator, { libraryIds: ["movies", "gone"], group: " " });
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
    const refuse = () => Response.json({ detail: "Plex is away" }, { status: 502 });
    mockFetchRoutes({
      "/api/collections/sets/preview": refuse,
      "/api/collection-groups/preview": refuse,
    });
    const generator = $state(defaultGenerator(["movies"]));
    edit(generator);
    await fireEvent.click(screen.getByRole("button", { name: "Preview collections" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Plex is away");
  });

  it("names the first of several libraries in what the set's criteria cannot test", () => {
    const generator = $state({
      ...defaultGenerator(["more", "movies"]),
      criteria: structuredClone(unoffered),
    });
    edit(generator, {
      libraries: [movies, { ...movies, id: "more", title: "More" }],
      libraryIds: ["more", "movies"],
    });
    expect(screen.getByText(/cannot be tested for .*Movies/)).toBeInTheDocument();
  });
});
