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
import {
  emptyGroup,
  type CriteriaTarget,
} from "../../../../lib/utils/collections/collectionCriteria";
import { mockFetchRoutes } from "../../../helpers/fetch";
import { collectionCapabilities, criteriaTarget } from "../../../helpers/fixtures";
import { chooseOption, renderWithQueryClient } from "../../../helpers/render";

const capabilities = collectionCapabilities();
const genre: FieldConditionOutput & { kind: "field" } = {
  kind: "field",
  field: "genre",
  operator: "is",
  value: "Drama",
};

function edit(
  group: FilterGroupOutput,
  overrides: Partial<CriteriaTarget> = {},
  label = "Criteria",
) {
  renderWithQueryClient(CriteriaEditor, {
    group: { current: group },
    target: criteriaTarget(overrides),
    label,
  });
}

describe("CriteriaEditor", () => {
  beforeEach(() => {
    queryClient.clear();
    criteriaClipboard.copied = null;
  });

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

  it("builds field and source conditions in nested any and all groups", async () => {
    mockFetchRoutes({
      "/api/collections/field-values": [{ value: "Action", label: "Action", count: 3 }],
    });
    const group = $state<FilterGroupOutput>(emptyGroup());
    edit(group, { fields: capabilities.fields.filter((field) => field.local) });

    await fireEvent.click(screen.getByRole("button", { name: "Condition" }));
    await chooseOption(screen.getByLabelText("Criteria condition 1 field"), "Genre");
    // The library's genres are listed, with how many titles hold each.
    await fireEvent.focus(screen.getByRole("combobox", { name: "Criteria condition 1 value" }));
    await fireEvent.click(await screen.findByRole("option", { name: /^Action\s*3 titles$/ }));

    await fireEvent.click(screen.getByRole("button", { name: "Group" }));
    const nested = within(screen.getByRole("group", { name: "Criteria group 1" }));
    await fireEvent.click(nested.getByRole("button", { name: "Condition" }));
    const subject = nested.getByLabelText("Criteria group 1 condition 1 field");
    await fireEvent.click(subject);
    expect(screen.getByText("Lists & tags")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /Sonarr tags/ })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    await fireEvent.click(screen.getByRole("option", { name: "MDBList" }));
    await chooseOption(nested.getByLabelText("Criteria group 1 condition 1 operator"), "not in");
    await fireEvent.change(nested.getByLabelText("Criteria group 1 condition 1 MDBList lists"), {
      target: { value: "user/list, other/list" },
    });
    await fireEvent.click(nested.getByRole("button", { name: "Condition" }));
    await chooseOption(nested.getByLabelText("Criteria group 1 condition 2 field"), "Date added");
    await chooseOption(nested.getByLabelText("Criteria group 1 condition 2 operator"), "is after");
    await fireEvent.input(nested.getByLabelText("Criteria group 1 condition 2 value"), {
      target: { value: "2020-01-31" },
    });
    await chooseOption(screen.getByLabelText("Criteria match"), "any");

    expect($state.snapshot(group)).toEqual({
      mode: "any",
      conditions: [{ kind: "field", field: "genre", operator: "is", value: "Action" }],
      groups: [
        {
          mode: "any",
          conditions: [
            {
              kind: "source",
              operator: "is_not",
              source: { type: "mdblist", identifiers: ["user/list", "other/list"] },
            },
            { kind: "field", field: "added", operator: "after", value: "2020-01-31" },
          ],
          groups: [],
        },
      ],
    });

    await fireEvent.click(screen.getByRole("button", { name: "Remove Criteria group 1" }));
    await fireEvent.click(screen.getByRole("button", { name: "Remove Criteria condition 1" }));
    expect($state.snapshot(group)).toEqual({ mode: "any", conditions: [], groups: [] });
    expect(screen.getByText("No conditions yet.")).toBeInTheDocument();
  });

  it("lets a number value be cleared and typed again", async () => {
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ kind: "field", field: "year", operator: "gt", value: 1990 }],
    });
    edit(group, { fields: capabilities.fields.filter((field) => field.local) });
    const value = screen.getByRole<HTMLInputElement>("spinbutton", {
      name: "Criteria condition 1 value",
    });

    await fireEvent.input(value, { target: { value: "" } });
    expect(value.value).toBe("");

    await fireEvent.input(value, { target: { value: "2001" } });
    expect(group.conditions[0]).toMatchObject({ value: 2001 });
  });

  it("duplicates, copies and pastes conditions and groups", async () => {
    mockFetchRoutes({
      "/api/collections/field-values": ["Action", "Comedy", "Drama"].map((value) => ({
        value,
        label: value,
        count: 1,
      })),
    });
    const source = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ ...genre, value: "Action" }],
      groups: [{ mode: "any", conditions: [{ ...genre, value: "Drama" }], groups: [] }],
    });
    const target = $state<FilterGroupOutput>(emptyGroup());
    edit(source, {}, "Source");
    edit(target, {}, "Target");
    expect(screen.queryByRole("button", { name: /^Paste copied/ })).toBeNull();

    await fireEvent.click(screen.getByRole("button", { name: "Duplicate Source condition 1" }));
    await fireEvent.click(screen.getByRole("button", { name: "Duplicate Source group 1" }));
    expect($state.snapshot(source.conditions)).toEqual([
      { ...genre, value: "Action" },
      { ...genre, value: "Action" },
    ]);
    expect(source.groups).toHaveLength(2);
    // A duplicate is its own condition, not a second view of the first.
    await fireEvent.input(screen.getByRole("combobox", { name: "Source condition 2 value" }), {
      target: { value: "Comedy" },
    });
    expect(source.conditions[0]).toMatchObject({ value: "Action" });

    await fireEvent.click(screen.getByRole("button", { name: "Copy Source condition 2" }));
    const paste = screen.getByRole("button", { name: "Paste copied condition into Target" });
    await fireEvent.click(paste);
    await fireEvent.click(paste);
    expect($state.snapshot(target.conditions)).toEqual([
      { ...genre, value: "Comedy" },
      { ...genre, value: "Comedy" },
    ]);
    await fireEvent.click(screen.getByRole("button", { name: "Copy Source group 1" }));
    await fireEvent.click(screen.getByRole("button", { name: "Paste copied group into Target" }));
    expect($state.snapshot(target.groups)).toEqual([
      { mode: "any", conditions: [{ ...genre, value: "Drama" }], groups: [] },
    ]);
  });

  it("types a tag value, as many as the library holds, and narrows the list to what is typed", async () => {
    mockFetchRoutes({
      "/api/collections/field-values": Array.from({ length: 600 }, (_, index) => ({
        value: `Actor ${index}`,
        label: `Actor ${index}`,
        count: 1,
      })),
    });
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ kind: "field", field: "genre", operator: "is", value: "Future genre" }],
    });
    edit(group);
    const value = screen.getByRole("combobox", { name: "Criteria condition 1 value" });
    // A value no title has, as a saved filter may hold, shows as it is.
    expect(value).toHaveValue("Future genre");

    await fireEvent.focus(value);
    const listed = () => within(screen.getByRole("listbox")).getAllByRole("option");
    await waitFor(() => expect(listed()).toHaveLength(50));
    await fireEvent.input(value, { target: { value: "actor 29" } });
    // Actor 29 and Actor 290 to 299, matched ignoring case.
    expect(listed()).toHaveLength(11);
    expect(group.conditions[0]).toMatchObject({ value: "actor 29" });
    await fireEvent.keyDown(value, { key: "ArrowDown" });
    await fireEvent.keyDown(value, { key: "ArrowDown" });
    await fireEvent.keyDown(value, { key: "Enter" });
    expect(group.conditions[0]).toMatchObject({ value: "Actor 290" });
    expect(value).toHaveValue("Actor 290");
    expect(screen.queryByRole("listbox")).toBeNull();

    await chooseOption(screen.getByLabelText("Criteria condition 1 field"), "Title");
    await chooseOption(screen.getByLabelText("Criteria condition 1 operator"), "contains");
    await fireEvent.input(screen.getByRole("combobox", { name: "Criteria condition 1 value" }), {
      target: { value: "Future" },
    });
    expect(group.conditions[0]).toMatchObject({ operator: "contains", value: "Future" });
  });

  it("chooses a collection by its title and keeps its ID, naming one that holds no title", async () => {
    mockFetchRoutes({
      "/api/collections/field-values": [
        { value: "7", label: "Letterboxd Top 250", count: 238 },
        { value: "8", label: "IMDb Top 250", count: 250 },
      ],
    });
    const collection = capabilities.fields.find((field) => field.field === "genre")!;
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ kind: "field", field: "genre", operator: "is", value: "12" }],
    });
    edit(group, { fields: [{ ...collection, label: "Collection", by_id: true }] });
    const value = screen.getByRole("combobox", { name: "Criteria condition 1 value" });
    await waitFor(() => expect(value).toHaveValue("Genre #12 (holds no title)"));

    await fireEvent.focus(value);
    await fireEvent.input(value, { target: { value: "letterboxd" } });
    // A typed title is no ID: only a listed collection is held.
    expect(group.conditions[0]).toMatchObject({ value: "12" });
    await fireEvent.click(screen.getByRole("option", { name: /^Letterboxd Top 250/ }));
    expect(group.conditions[0]).toMatchObject({ value: "7" });
    expect(value).toHaveValue("Letterboxd Top 250");

    // A title typed whole is taken; anything else leaves the choice as it was.
    await fireEvent.input(value, { target: { value: "imdb top 250" } });
    await fireEvent.blur(value);
    expect(group.conditions[0]).toMatchObject({ value: "8" });
    await fireEvent.input(value, { target: { value: "Nothing like it" } });
    await fireEvent.blur(value);
    expect(group.conditions[0]).toMatchObject({ value: "8" });
    expect(value).toHaveValue("IMDb Top 250");
  });

  it.each([
    { kind: "field", field: "unplayed", operator: "is", value: true },
    { kind: "field", field: "year", operator: "gte", value: 2020 },
    { kind: "field", field: "added", operator: "in_last", value: 7 },
  ] satisfies FieldConditionOutput[])(
    "keeps $field values typed while editing",
    async (condition) => {
      const group = $state<FilterGroupOutput>({ ...emptyGroup(), conditions: [condition] });
      edit(group);
      const input = screen.getByLabelText("Criteria condition 1 value");
      if (condition.field === "unplayed") {
        await chooseOption(input, "false");
        expect(group.conditions[0]).toMatchObject({ value: false });
        await chooseOption(input, "true");
        expect(group.conditions[0]).toMatchObject({ value: true });
      } else {
        await fireEvent.input(input, { target: { value: "0" } });
        expect(group.conditions[0]).toMatchObject({ value: 0 });
        await fireEvent.input(input, { target: { value: "12" } });
        expect(group.conditions[0]).toMatchObject({ value: 12 });
      }
    },
  );

  it("can replace a saved field that this server no longer offers", async () => {
    mockFetchRoutes({ "/api/collections/field-values": [] });
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ kind: "field", field: "studio", operator: "is", value: "Studio" }],
    });
    edit(group);
    const fieldPicker = screen.getByLabelText("Criteria condition 1 field");
    expect(fieldPicker).toHaveTextContent("Studio (unavailable)");
    await fireEvent.click(fieldPicker);
    expect(screen.queryByRole("option", { name: /Studio/ })).toBeNull();
    expect(
      screen.getByText("Studio cannot be tested for Movies on Plex; choose another field."),
    ).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("option", { name: "Title" }));
    await fireEvent.input(screen.getByLabelText("Criteria condition 1 value"), {
      target: { value: "Saga" },
    });
    expect(group.conditions[0]).toMatchObject({ field: "title", value: "Saga" });
  });

  it("retries unavailable choices and displays server choices without invented counts", async () => {
    let failed = true;
    mockFetchRoutes({
      "/api/collections/field-values": () =>
        failed
          ? Response.json({ detail: "Unavailable" }, { status: 422 })
          : Response.json([{ value: "English", label: "English", count: 0 }]),
    });
    const group = $state<FilterGroupOutput>({
      ...emptyGroup(),
      conditions: [{ kind: "field", field: "genre", operator: "is", value: "" }],
    });
    edit(group);
    const retry = await screen.findByRole("button", { name: "Retry available values" });
    failed = false;
    await fireEvent.click(retry);
    // Plex lists its values without counts, so none are shown.
    const value = screen.getByRole("combobox", { name: "Criteria condition 1 value" });
    await fireEvent.focus(value);
    await fireEvent.click(await screen.findByRole("option", { name: "English" }));
    expect(group.conditions[0]).toMatchObject({ value: "English" });
  });
});
