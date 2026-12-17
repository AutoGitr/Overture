import { describe, expect, it } from "vitest";
import type { ConditionOutput, FilterGroupOutput } from "../../../../generated/rest/types.gen";
import type { LIBRARY_STATUS_FIELDS } from "../../../../generated/settings";
import {
  criteriaPredicate,
  isEmptyCriteria,
  serverConditions,
} from "../../../../lib/utils/sidebar/libraryCriteria";
import { emptyGroup } from "../../../../lib/utils/collections/collectionCriteria";
import { mediaSummary } from "../../../helpers/fixtures";

const horror = { kind: "field", field: "genre", operator: "is", value: "Horror" } as const;
const unarted = { kind: "field", field: "art_status", operator: "is", value: "MISSING" } as const;
const narrow = { kind: "field", field: "poster_width", operator: "lt", value: 1000 } as const;
const unmonitored = { kind: "field", field: "monitored", operator: "is", value: false } as const;

describe("library criteria", () => {
  it("asks the server only about metadata and sources, in evaluation order", () => {
    const actor = { kind: "field", field: "actor", operator: "is", value: "Lead" } as const;
    const group: FilterGroupOutput = {
      mode: "all",
      conditions: [horror, unarted],
      groups: [{ mode: "any", conditions: [narrow, actor], groups: [] }],
    };

    expect(serverConditions(group)).toEqual([horror, actor]);
  });

  it("combines live status with what the server matched", () => {
    const items = [
      mediaSummary({
        id: 1,
        title: "Unarted horror",
        art_status: "missing",
        assets: { poster: { width: null } },
      }),
      mediaSummary({
        id: 2,
        title: "Narrow horror",
        art_status: "complete",
        assets: { poster: { width: 500 } },
      }),
      mediaSummary({ id: 3, title: "Unarted drama", art_status: "missing" }),
      mediaSummary({
        id: 4,
        title: "Unmonitored horror",
        art_status: "complete",
        monitored: false,
      }),
    ];
    const group: FilterGroupOutput = {
      mode: "all",
      conditions: [horror],
      groups: [
        { mode: "any", conditions: [unarted, narrow, unmonitored], groups: [] },
        emptyGroup(),
      ],
    };

    const matches = criteriaPredicate(group, [[1, 2, 4]]);

    // Tags compare without case, as the server compares them.
    expect(items.filter(matches).map((item) => item.title)).toEqual([
      "Unarted horror",
      "Narrow horror",
      "Unmonitored horror",
    ]);
    expect(isEmptyCriteria({ ...emptyGroup(), groups: [emptyGroup("any")] })).toBe(true);
    expect(isEmptyCriteria(group)).toBe(false);
  });

  const item = mediaSummary({
    assets: {
      poster: { status: "complete", source: "tmdb", width: 1000 },
      theme: { status: "missing", duration: 60 },
    },
    metadata_issues: ["no_tmdb_id"],
  });
  const matches = (
    field: (typeof LIBRARY_STATUS_FIELDS)[number],
    operator: ConditionOutput["operator"],
    value: string | number | boolean,
  ) =>
    criteriaPredicate(
      { mode: "all", conditions: [{ kind: "field", field, operator, value }], groups: [] },
      [],
    )(item);

  it.each([
    ["is", [false, true, false]],
    ["is_not", [true, false, true]],
    ["gt", [true, false, false]],
    ["gte", [true, true, false]],
    ["lt", [false, false, true]],
    ["lte", [false, true, true]],
  ] as const)("compares a width with %s", (operator, expected) => {
    expect([999, 1000, 1001].map((value) => matches("poster_width", operator, value))).toEqual(
      expected,
    );
  });

  it("matches a status, source or issue by name, and nothing a title has no value of", () => {
    expect(matches("poster_status", "is", "complete")).toBe(true);
    expect(matches("poster_source", "is_not", "tpdb")).toBe(true);
    expect(matches("metadata_issue", "is", "no_tmdb_id")).toBe(true);
    expect(matches("theme_status", "is", "complete")).toBe(false);
    expect(matches("theme_length", "gte", 60)).toBe(true);
    expect(matches("theme_source", "is", "download")).toBe(false);
    expect(matches("background_width", "lt", 5000)).toBe(false);
    expect(matches("monitored", "is_not", !item.monitored)).toBe(true);
  });

  it.each<[Partial<ConditionOutput>, Parameters<typeof mediaSummary>[0]]>([
    [
      { field: "background_status", value: "partial" },
      { assets: { background: { status: "partial" } } },
    ],
    [{ field: "season_posters_status", value: "partial" }, { season_posters_status: "partial" }],
    [{ field: "background_source", value: "tmdb" }, { assets: { background: { source: "tmdb" } } }],
    [{ field: "season_posters_source", value: "tmdb" }, { season_posters_sources: ["tmdb"] }],
    [{ field: "season_posters_width", value: 500 }, { season_posters_width: 500 }],
    [{ field: "incorrect_aspect_ratio", value: true }, { has_incorrect_aspect_ratio: true }],
    [{ field: "overturedb_complete", value: true }, { catalog_complete: true }],
    [{ field: "themerrdb_theme", value: true }, { catalog_themerrdb: true }],
    [
      { field: "overturedb_poster", value: "same" },
      {
        catalog_selections: { poster: "same", background: null, season_posters: null, theme: null },
      },
    ],
  ] as never)("tells %j from a title without it", (condition, matching) => {
    const test = criteriaPredicate(
      {
        mode: "all",
        conditions: [{ kind: "field", operator: "is", ...condition } as ConditionOutput],
        groups: [],
      },
      [],
    );
    expect(test(mediaSummary(matching))).toBe(true);
    expect(test(mediaSummary({}))).toBe(false);
  });
});
