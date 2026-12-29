import { fireEvent, screen, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import type { CollectionSourceOutput } from "../../../../generated/rest/types.gen";
import SourceFields from "../../../../lib/components/collections/SourceFields.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { newSource } from "../../../../lib/utils/collections/collectionCriteria";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { appSettings, collectionCapabilities } from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

describe("SourceFields", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings({ tmdb_configured: true }));
  });

  it("offers Sonarr's tags", async () => {
    mockFetchRoutes({ "/api/collections/arr-tags": [{ id: 1, label: "weekly" }] });
    const source = $state<CollectionSourceOutput>({ type: "sonarr_tag", tags: [] });
    renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "show",
      label: "Tags",
    });
    await fireEvent.click(await screen.findByRole("button", { name: "weekly" }));
    expect($state.snapshot(source)).toEqual({ type: "sonarr_tag", tags: ["weekly"] });
  });

  it("takes TMDB lists by ID or link", async () => {
    const source = $state<CollectionSourceOutput>({ type: "tmdb_list", list_ids: [] });
    renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "movie",
      label: "List",
    });
    const input = screen.getByLabelText("List TMDB list IDs");
    await fireEvent.input(input, { target: { value: "123" } });
    await fireEvent.change(input, { target: { value: "123" } });
    expect($state.snapshot(source)).toEqual({ type: "tmdb_list", list_ids: [123] });
  });

  it("names a person by hand, or not at all", async () => {
    const source = $state<CollectionSourceOutput>({
      type: "tmdb_person",
      person_id: 525,
      person_name: null,
      roles: ["actor"],
    });
    renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "movie",
      label: "Person",
    });
    const name = screen.getByLabelText("Person person name");
    await fireEvent.input(name, { target: { value: "Nolan" } });
    expect(source).toMatchObject({ person_name: "Nolan" });
    await fireEvent.input(name, { target: { value: "" } });
    expect(source).toMatchObject({ person_name: null });
  });

  it("keeps a chart's last length while the field is blank", async () => {
    mockFetchRoutes({ "/api/collections/capabilities": { charts: ["popular"] } });
    const source = $state<CollectionSourceOutput>({
      type: "tmdb_chart",
      chart: "popular",
      limit: 50,
    });
    renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "movie",
      label: "Chart",
    });
    await fireEvent.input(screen.getByLabelText("Chart chart length"), {
      target: { value: "" },
    });
    expect(source).toMatchObject({ limit: 50 });
  });

  it("adds each show found on TMDB once", async () => {
    mockFetchRoutes({
      "/api/tmdb/search": {
        results: [
          { kind: "item", tmdb_id: 1399, title: "Thrones", year: 2011, media_type: "show" },
          { kind: "item", tmdb_id: 1400, title: "Undated", year: null, media_type: "show" },
          { kind: "collection", tmdb_id: 7, title: "Not a show" },
        ],
      },
    });
    const source = $state<CollectionSourceOutput>({ type: "tmdb_item", tmdb_ids: [] });
    renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "show",
      label: "Shows",
    });
    expect(screen.getByLabelText("Shows TMDB IDs")).toHaveAttribute(
      "placeholder",
      expect.stringContaining("TMDB show IDs"),
    );
    const search = screen.getByPlaceholderText("Search TMDB shows to add");
    for (let pass = 0; pass < 2; pass++) {
      await fireEvent.input(search, { target: { value: "Thrones" } });
      await fireEvent.keyDown(search, { key: "s" });
      await fireEvent.keyDown(search, { key: "Enter" });
      expect(await screen.findByRole("button", { name: "Add Undated" })).toBeInTheDocument();
      expect(screen.queryByText("Not a show")).toBeNull();
      await fireEvent.click(screen.getByRole("button", { name: /Thrones.*2011/ }));
      expect(screen.getByText("Added Thrones")).toBeInTheDocument();
    }
    expect($state.snapshot(source)).toEqual({ type: "tmdb_item", tmdb_ids: [1399] });
  });

  it("adds each MDBList list found once", async () => {
    mockFetchRoutes({
      "/api/collections/mdblist-lists": [
        { id: 5, name: "Oscars", owner: "ann", items: 90 },
        { id: 6, name: "Cult", owner: "bo", items: null },
      ],
    });
    const source = $state<CollectionSourceOutput>({ type: "mdblist", identifiers: ["5"] });
    renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "movie",
      label: "Lists",
    });
    const search = screen.getByPlaceholderText("Search MDBList lists to add");
    for (const name of [/Oscars.*ann, 90 titles/, /Cult.*bo$/]) {
      await fireEvent.input(search, { target: { value: "films" } });
      await fireEvent.click(screen.getByRole("button", { name: "Search Lists" }));
      await fireEvent.click(await screen.findByRole("button", { name }));
    }
    expect($state.snapshot(source)).toEqual({ type: "mdblist", identifiers: ["5", "6"] });
  });

  it("edits person credits and offers the configured Radarr tags", async () => {
    mockFetchRoutes({ "/api/collections/arr-tags": [{ id: 1, label: "criterion" }] });
    const person = $state<CollectionSourceOutput>({
      type: "tmdb_person",
      person_id: 0,
      person_name: null,
      roles: ["actor"],
    });
    const tags = $state<CollectionSourceOutput>({ type: "radarr_tag", tags: [] });
    renderWithQueryClient(SourceFields, {
      source: { current: person },
      mediaType: "movie",
      label: "Person",
    });
    renderWithQueryClient(SourceFields, {
      source: { current: tags },
      mediaType: "movie",
      label: "Tags",
    });

    await fireEvent.input(screen.getByLabelText("Person TMDB person ID"), {
      target: { value: "525" },
    });
    const credits = within(screen.getByRole("group", { name: "Person credits" }));
    await fireEvent.click(credits.getByLabelText("Director"));
    await fireEvent.click(credits.getByLabelText("Actor"));
    expect($state.snapshot(person)).toEqual({
      type: "tmdb_person",
      person_id: 525,
      person_name: null,
      roles: ["director"],
    });
    // The last credit stays, as a person source needs one.
    expect(credits.getByLabelText("Director")).toBeDisabled();

    await fireEvent.click(await screen.findByRole("button", { name: "criterion" }));
    expect($state.snapshot(tags)).toEqual({ type: "radarr_tag", tags: ["criterion"] });
    expect(screen.getByRole("button", { name: "criterion" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("shows a tag the condition names even when Radarr lacks it", async () => {
    mockFetchRoutes({ "/api/collections/arr-tags": [{ id: 1, label: "criterion" }] });
    const tags = $state<CollectionSourceOutput>({ type: "radarr_tag", tags: ["requested"] });
    renderWithQueryClient(SourceFields, {
      source: { current: tags },
      mediaType: "movie",
      label: "Tags",
    });

    const named = await screen.findByRole("button", { name: "requested" });
    expect(named).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "criterion" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
  });

  it("picks people and franchises from a TMDB search", async () => {
    mockFetchRoutes({
      "/api/tmdb/people/search": {
        results: [
          {
            tmdb_id: 525,
            name: "Christopher Nolan",
            known_for_department: "Directing",
            profile_url: null,
            profile_preview_url: null,
          },
        ],
      },
      "/api/tmdb/search": {
        results: [
          {
            kind: "collection",
            tmdb_id: 10,
            title: "Star Wars Collection",
            poster_url: null,
            poster_preview_url: null,
          },
        ],
      },
    });
    const person = $state<CollectionSourceOutput>(newSource("tmdb_person"));
    const franchise = $state<CollectionSourceOutput>({ type: "tmdb_collection", collection_id: 0 });
    renderWithQueryClient(SourceFields, {
      source: { current: person },
      mediaType: "movie",
      label: "Person",
    });
    renderWithQueryClient(SourceFields, {
      source: { current: franchise },
      mediaType: "movie",
      label: "Saga",
    });

    // One field searches and then holds the chosen ID.
    const personField = screen.getByLabelText("Person TMDB person ID");
    await fireEvent.input(personField, { target: { value: "Nolan" } });
    expect(personField).toBeInvalid();
    await fireEvent.click(screen.getByRole("button", { name: "Search Person" }));
    await fireEvent.click(await screen.findByRole("button", { name: /Christopher Nolan/ }));
    expect($state.snapshot(person)).toMatchObject({
      person_id: 525,
      person_name: "Christopher Nolan",
    });
    expect(personField).toHaveValue("525");
    expect(personField).toBeValid();

    const sagaField = screen.getByLabelText("Saga TMDB franchise ID");
    await fireEvent.input(sagaField, { target: { value: "Star Wars" } });
    await fireEvent.keyDown(sagaField, { key: "Enter" });
    await fireEvent.click(await screen.findByRole("button", { name: "Star Wars Collection" }));
    expect($state.snapshot(franchise)).toEqual({ type: "tmdb_collection", collection_id: 10 });
    expect(sagaField).toHaveValue("10");
    expect(screen.getByText("Star Wars Collection")).toBeInTheDocument();
  });

  it("picks a TMDB chart and how many of its titles count", async () => {
    mockFetchRoutes({ "/api/collections/capabilities": collectionCapabilities() });
    const chart = $state<CollectionSourceOutput>({
      type: "tmdb_chart",
      chart: "popular",
      limit: 100,
    });
    renderWithQueryClient(SourceFields, {
      source: { current: chart },
      mediaType: "movie",
      label: "Chart",
    });
    await chooseOption(screen.getByLabelText("Chart TMDB chart"), "Trending this week");
    await fireEvent.input(screen.getByLabelText("Chart chart length"), {
      target: { value: "25" },
    });
    expect($state.snapshot(chart)).toEqual({
      type: "tmdb_chart",
      chart: "trending_week",
      limit: 25,
    });
  });

  it("offers manual TMDB IDs without TMDB configured and adds title search when configured", async () => {
    settingsState.load(appSettings({ tmdb_configured: false }));
    const source = $state<CollectionSourceOutput>({
      type: "tmdb_item",
      tmdb_ids: [550],
    });
    const { rerender } = renderWithQueryClient(SourceFields, {
      source: { current: source },
      mediaType: "movie",
      label: "Title list",
    });

    expect(screen.getByLabelText("Title list TMDB IDs")).toBeInTheDocument();
    expect(screen.queryByPlaceholderText("Search TMDB movies to add")).toBeNull();

    settingsState.load(appSettings({ tmdb_configured: true }));
    await rerender({});
    expect(screen.getByPlaceholderText("Search TMDB movies to add")).toBeInTheDocument();
  });
});
