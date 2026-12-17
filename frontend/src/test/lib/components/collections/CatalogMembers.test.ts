import { fireEvent, render, screen } from "@testing-library/svelte";
import { expect, it } from "vitest";
import type { TmdbItemResult } from "../../../../generated/rest/types.gen";
import CatalogMembers from "../../../../lib/components/collections/CatalogMembers.svelte";
import { route } from "../../../../lib/router/routes";
import { mediaSummary } from "../../../helpers/fixtures";

const found: TmdbItemResult = {
  kind: "item",
  tmdb_id: 11,
  title: "Star Wars",
  year: 1977,
  media_type: "movie",
  poster_url: null,
  poster_preview_url: null,
  existing_item_id: null,
} as TmdbItemResult;

it("opens each title where it is known: the catalog, the library, or TMDB", async () => {
  render(CatalogMembers, {
    members: [
      { ...mediaSummary({ id: 1, title: "Alien", year: null }), catalog_entry_key: "alien-348" },
      { ...mediaSummary({ id: 2, title: "Sequel" }), catalog_entry_key: null },
      { ...found, tmdb_id: 12, title: "Held", existing_item_id: 9 },
      found,
    ],
  });
  expect(screen.getAllByText("In library")).toHaveLength(3);

  for (const [name, path] of [
    [/Alien/, "alien-348"],
    [/Sequel/, "/movies/2-"],
    [/Held/, "/movies/9-"],
    [/Star Wars \(1977\)/, "tmdb-11"],
  ] as const) {
    await fireEvent.click(screen.getByRole("button", { name }));
    await expect.poll(() => route.pathname).toContain(path);
  }
});

it("says when a collection has no members", () => {
  render(CatalogMembers, { members: [] });
  expect(screen.getByText("No members found.")).toBeInTheDocument();
});
