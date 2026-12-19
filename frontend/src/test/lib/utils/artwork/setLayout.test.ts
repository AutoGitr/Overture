import { describe, expect, it } from "vitest";
import {
  aspectOf,
  layOutSets,
  SET_GAP,
  SET_PADDING,
  type PlacedSet,
} from "../../../../lib/utils/artwork/setLayout";
import { artCandidate } from "../../../helpers/fixtures";

const POSTER = 2 / 3;
const BACKGROUND = 16 / 9;
const set = (name: string, ...aspects: number[]) => ({ set: name, aspects });
const repeat = (count: number, ...aspects: number[]) =>
  Array.from({ length: count }, () => aspects).flat();

/** How wide each row turns out once the browser wraps *widths* in *available*. */
function wrap(widths: number[], available: number): number[] {
  const rows: number[] = [];
  for (const width of widths) {
    const joined = (rows.at(-1) ?? Infinity) + SET_GAP + width;
    if (joined <= available + 0.01) rows[rows.length - 1] = joined;
    else rows.push(width);
  }
  return rows;
}
const imageRows = ({ width, imageWidths }: PlacedSet<string>) =>
  wrap(imageWidths, width - 2 * SET_PADDING);

describe("layOutSets", () => {
  it.each([340, 700, 1100, 1534, 2400])("fills every row of a large Set in %i pixels", (width) => {
    for (const images of [
      repeat(8, POSTER, BACKGROUND),
      [...repeat(9, POSTER), ...repeat(8, BACKGROUND)],
      repeat(40, POSTER),
    ]) {
      const [placed] = layOutSets([set("saga", ...images)], width);
      expect(placed!.width).toBe(width);
      expect(placed!.imageWidths).toHaveLength(images.length);
      for (const row of imageRows(placed!)) expect(row).toBeCloseTo(width - 2 * SET_PADDING, 0);
    }
  });

  it("stretches Sets that share a row over all of it, their images equally tall", () => {
    const placed = layOutSets(
      [set("a", POSTER, BACKGROUND), set("b", POSTER), set("c", POSTER)],
      1100,
    );
    expect(
      wrap(
        placed.map(({ width }) => width),
        1100,
      ),
    ).toHaveLength(1);
    expect(placed[0]!.width + placed[1]!.width + placed[2]!.width + 2 * SET_GAP).toBeGreaterThan(
      1097,
    );
    // A fraction would be rounded differently by each browser.
    for (const { width } of placed) expect(Number.isSafeInteger(width)).toBe(true);
    expect(placed[0]!.imageWidths[0]).toBe(placed[1]!.imageWidths[0]);
  });

  it("moves a small Set up beside one that left room", () => {
    const placed = layOutSets(
      [set("small", POSTER), set("large", ...repeat(12, POSTER)), set("later", POSTER, POSTER)],
      1100,
    );
    expect(placed.map(({ set: name }) => name)).toEqual(["small", "later", "large"]);
  });

  it("keeps the usual height where too little shares a row to fill it", () => {
    const sets = Array.from({ length: 5 }, (_, index) => set(String(index), ...repeat(4, POSTER)));
    const placed = layOutSets(sets, 1700);
    const last = placed.at(-1)!.imageWidths[0]!;
    expect(last).toBeCloseTo(190, 0);
    // Rows that are full stay close to it.
    expect(placed[0]!.imageWidths[0]! / last).toBeCloseTo(1, 0);
    expect(
      wrap(
        placed.map(({ width }) => width),
        1700,
      ),
    ).toHaveLength(3);
  });

  it("puts two Sets of one poster beside each other on a phone", () => {
    const placed = layOutSets([set("a", POSTER), set("b", POSTER)], 340);
    expect(
      wrap(
        placed.map(({ width }) => width),
        340,
      ),
    ).toHaveLength(1);
  });
});

it("reads an image's shape from its size, or else from its slot", () => {
  const piece = (art_type: "poster" | "background", width: number | null) => ({
    target: "Dark",
    slot: { art_type, item_id: 1, season_id: null, collection_id: null, tmdb_id: null },
    art: artCandidate({ width, height: 1000 }),
    selected: false,
    in_library: true,
  });
  expect(aspectOf(piece("poster", 700))).toBeCloseTo(0.7);
  expect(aspectOf(piece("poster", null))).toBeCloseTo(POSTER);
  expect(aspectOf(piece("background", null))).toBeCloseTo(BACKGROUND);
});
