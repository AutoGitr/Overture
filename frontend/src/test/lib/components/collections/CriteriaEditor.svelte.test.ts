import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import type {
  FieldConditionOutput,
  FilterGroupOutput,
  SavedFilterRead,
} from "../../../../generated/rest/types.gen";
import CriteriaEditor from "../../../../lib/components/collections/CriteriaEditor.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { criteriaClipboard } from "../../../../lib/stores/criteriaClipboard.svelte";
import { emptyGroup } from "../../../../lib/utils/collections/collectionCriteria";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { collectionCapabilities } from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

const capabilities = collectionCapabilities();
const genre: FieldConditionOutput & { kind: "field" } = {
  kind: "field",
  field: "genre",
  operator: "is",
  value: "Drama",
};

function edit(group: FilterGroupOutput, overrides: Record<string, unknown> = {}) {
  renderWithQueryClient(CriteriaEditor, {
    group: { current: group },
    fields: capabilities.fields,
    sources: capabilities.sources,
    mediaType: "movie",
    libraryId: "movies",
    scope: "Movies on Plex",
    label: "Criteria",
    ...overrides,
  });
}

describe("CriteriaEditor", () => {
  beforeEach(() => queryClient.clear());

  it("adds groups that match the other way, down to three deep", async () => {
    mockFetchRoutes({});
    const group = $state<FilterGroupOutput>(emptyGroup());
    edit(group);
    for (const name of ["Criteria", "Criteria group 1", "Criteria group 1 group 1"]) {
      const [add] = within(screen.getByRole("group", { name })).getAllByRole("button", {
        name: "Group",
      });
      await fireEvent.click(add!);
    }
    expect($state.snapshot(group)).toMatchObject({
      mode: "all",
      groups: [{ mode: "any", groups: [{ mode: "all", groups: [{ mode: "any" }] }] }],
    });
    const deepest = screen.getByRole("group", { name: "Criteria group 1 group 1 group 1" });
    expect(within(deepest).queryByRole("button", { name: "Group" })).toBeNull();
    criteriaClipboard.copyGroup("movie", emptyGroup());
    expect(
      await within(deepest).findByRole("button", { name: /^Paste copied group into/ }),
    ).toHaveAttribute("title", "Groups nest only this deep");
  });

  it("says what it cannot paste, and why", async () => {
    mockFetchRoutes({});
    const group = $state<FilterGroupOutput>(emptyGroup());
    criteriaClipboard.copyCondition("movie", genre);
    edit(group, { fields: [] });
    const paste = screen.getByRole("button", { name: "Paste copied condition into Criteria" });
    expect(paste).toBeDisabled();
    expect(paste).toHaveAttribute("title", "These criteria cannot test the copied condition");
  });

  it("inserts a copy of a saved filter", async () => {
    const saved: SavedFilterRead = {
      id: 3,
      name: "Dramas",
      criteria: { ...emptyGroup(), conditions: [genre] },
      media_type: null,
      media_types: ["movie"],
      unavailable: {},
    };
    mockFetchRoutes({ "/api/library/filters/saved": [saved] });
    const group = $state<FilterGroupOutput>(emptyGroup());
    edit(group);
    await chooseOption(await screen.findByLabelText("Add a saved filter to Criteria"), "Dramas");
    expect($state.snapshot(group.groups)).toEqual([saved.criteria]);
  });

  it("chooses a fixed value, saying when the one held is not offered", async () => {
    const field = capabilities.fields.find((each) => each.field === "genre")!;
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [genre, { ...genre, value: "drama" }, { ...genre, value: "" }],
    });
    const choices = [{ value: "Comedy", label: "Comedy film" }];
    edit(group, { fields: [{ ...field, choices, ignores_case: false }] });
    const value = (index: number) => screen.getByLabelText(`Criteria condition ${index} value`);
    expect(value(1)).toHaveTextContent("Drama (not one of its values)");
    expect(value(3)).toHaveTextContent("Choose a value");
    await chooseOption(value(1), "Comedy film");
    expect(group.conditions[0]).toMatchObject({ value: "Comedy" });
  });

  it("matches a fixed value whatever its case, where its field does", () => {
    const field = capabilities.fields.find((each) => each.field === "genre")!;
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ ...genre, value: "comedy" }],
    });
    const choices = [{ value: "Comedy", label: "Comedy film" }];
    edit(group, { fields: [{ ...field, choices, ignores_case: true }] });
    expect(screen.getByLabelText("Criteria condition 1 value")).toHaveTextContent("Comedy film");
  });

  it("asks TMDB for keywords once typing pauses", async () => {
    const { calls } = mockFetchRoutes({
      "/api/collections/field-values": [
        { value: "heist", label: "heist", count: 2 },
        { value: "heist gone wrong", label: "heist gone wrong", count: 0 },
      ],
    });
    const field = capabilities.fields.find((each) => each.field === "genre")!;
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ ...genre, field: "tmdb_keyword", value: "" }],
    });
    edit(group, { fields: [{ ...field, field: "tmdb_keyword", label: "TMDB keyword" }] });
    const value = screen.getByRole("combobox", { name: "Criteria condition 1 value" });
    await fireEvent.focus(value);
    await fireEvent.input(value, { target: { value: "heist " } });
    await waitFor(() => expect(calls.some((call) => call.url.includes("query=heist"))).toBe(true));
    await fireEvent.input(value, { target: { value: "heist" } });
    expect(await screen.findByText("On TMDB, no title yet")).toBeInTheDocument();
    expect(screen.getByText("2 titles")).toBeInTheDocument();
  });
});
