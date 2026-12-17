import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import type { CollectionSourceOutput } from "../../../../generated/rest/types.gen";
import SourceFields from "../../../../lib/components/collections/SourceFields.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { appSettings } from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

describe("SourceFields", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings({ tmdb_configured: true }));
  });

  it("offers Sonarr's tags", async () => {
    mockFetchRoutes({ "/api/collections/tags/sonarr": [{ id: 1, label: "weekly" }] });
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
});
