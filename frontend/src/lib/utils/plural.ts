/** "1 collection", "2 collections": a count with its noun in the right number. */
export function countOf(count: number, singular: string, plural = `${singular}s`): string {
  return `${count} ${count === 1 ? singular : plural}`;
}

const names = new Intl.ListFormat("en", { type: "conjunction" });

/** Names as a sentence lists them: "A", "A and B", "A, B, and C". */
export function listOf(items: readonly string[]): string {
  return names.format(items);
}
