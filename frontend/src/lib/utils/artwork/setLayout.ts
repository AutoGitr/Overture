import type { ArtSetPiece } from "../../../generated/rest/types.gen";

/**
 * Where Mediux Sets and their images go so that every row is full: a row's
 * images stand equally tall, at the height that makes them fill its width.
 */

/** Between images, and between Sets, in pixels. */
export const SET_GAP = 12;
/** Between a Set's border and its images, with the border, in pixels. */
export const SET_PADDING = 13;

/** The height images are kept near; two Sets of one poster share a phone's row. */
const imageHeight = (width: number) => (width < 480 ? 200 : 285);
/** How far from that height a row of Sets may be drawn to fill its width. */
const SMALLEST = 0.75;
const LARGEST = 1.2;

/** An image's width over its height, as its slot has it when Mediux names no size. */
export function aspectOf({ art, slot }: ArtSetPiece): number {
  if (art.width && art.height) return art.width / art.height;
  return slot.art_type === "background" ? 16 / 9 : 2 / 3;
}

type MeasuredSet<T> = {
  set: T;
  /** Each image's width over its height. */
  aspects: readonly number[];
};

export type PlacedSet<T> = {
  set: T;
  width: number;
  /** Before rounding: images are to grow or shrink by what fills their row. */
  imageWidths: number[];
};

const total = (values: readonly number[]) => values.reduce((sum, value) => sum + value, 0);

/** How tall images side by side are when they fill *width*. */
const heightToFill = (aspects: readonly number[], width: number) =>
  (width - SET_GAP * (aspects.length - 1)) / total(aspects);

/** Break images into full rows, choosing the breaks that keep them nearest *height*. */
function fillRows(aspects: readonly number[], width: number, height: number): number[] {
  // The best way to lay out the first n images, for every n in turn.
  let best = { cost: 0, widths: new Array<number>() };
  const bests = [best];
  for (let end = 1; end <= aspects.length; end++) {
    best = { cost: Infinity, widths: [] };
    for (const [start, before] of bests.entries()) {
      const row = aspects.slice(start, end);
      const filled = heightToFill(row, width);
      // Gaps alone can be wider than the row.
      const cost = filled > 0 ? before.cost + Math.log(filled / height) ** 2 : Infinity;
      if (cost >= best.cost) continue;
      best = { cost, widths: [...before.widths, ...row.map((aspect) => aspect * filled)] };
    }
    bests.push(best);
  }
  return best.widths;
}

/** What a row of Sets holds besides images: gaps, borders and padding. */
const spacing = (row: readonly MeasuredSet<unknown>[]) =>
  SET_GAP * (row.length - 1) +
  total(row.map(({ aspects }) => 2 * SET_PADDING + SET_GAP * (aspects.length - 1)));

/** How tall the images of Sets side by side are when they fill *width*. */
const rowHeight = (row: readonly MeasuredSet<unknown>[], width: number) =>
  (width - spacing(row)) / total(row.flatMap(({ aspects }) => aspects));

/**
 * Lay Sets out across *width*, in the order to show them. A Set too wide to
 * share a row breaks its images into rows of its own; a smaller one goes to the
 * first row with room for it, which can be above a Set listed before it. Where
 * too little shares a row to fill it, its images keep the usual height.
 */
export function layOutSets<T>(sets: readonly MeasuredSet<T>[], width: number): PlacedSet<T>[] {
  const height = imageHeight(width);
  /** How a row that fills the width compares to the usual height. */
  const scaleOf = (row: readonly MeasuredSet<T>[]) => rowHeight(row, width) / height;
  const hasRoom = (row: readonly MeasuredSet<T>[], added: MeasuredSet<T>) => {
    const scale = scaleOf(row);
    const joined = scaleOf([...row, added]);
    // A row that is full already takes another only to come nearer that height.
    return joined >= SMALLEST && (scale > LARGEST || scale * joined > 1);
  };
  const rows: MeasuredSet<T>[][] = [];
  for (const measured of sets) {
    const roomy = rows.find((row) => hasRoom(row, measured));
    if (roomy) roomy.push(measured);
    else rows.push([measured]);
  }
  return rows.flatMap((row) => {
    const scale = scaleOf(row);
    if (scale < SMALLEST) {
      return row.map(({ set, aspects }) => ({
        set,
        width,
        imageWidths: fillRows(aspects, width - 2 * SET_PADDING, height),
      }));
    }
    const shared = scale > LARGEST ? height : scale * height;
    return row.map(({ set, aspects }) => {
      const imageWidths = aspects.map((aspect) => aspect * shared);
      const wide = total(imageWidths) + SET_GAP * (aspects.length - 1) + 2 * SET_PADDING;
      // Browsers round a fraction each their own way, which could add up to more than the row.
      return { set, width: Math.floor(wide), imageWidths };
    });
  });
}
