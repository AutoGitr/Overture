import { fireEvent, render, screen } from "@testing-library/svelte";
import { describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "svelte";
import SidebarControls from "../../../../lib/components/sidebar/SidebarControls.svelte";
import {
  searchFieldOptions,
  searchPlaceholder,
} from "../../../../lib/utils/sidebar/sidebarSearches";
import type { SidebarMode, SidebarTab } from "../../../../lib/utils/sidebar/sidebarShared";
import { sortMenu } from "../../../../lib/utils/sidebar/sidebarSorts";

type ListOptions = {
  mode?: SidebarMode;
  tab?: SidebarTab;
  tmdbConfigured?: boolean;
};

/** Renders the controls with the fields the sidebar passes for a list. */
function renderControls(props: Partial<ComponentProps<typeof SidebarControls>> & ListOptions = {}) {
  const { mode = "items", tab = "movie", tmdbConfigured = false, ...rest } = props;
  const searchField: Parameters<typeof searchPlaceholder>[2] = rest.searchField ?? "title";
  const handlers = {
    onOpenFilters: vi.fn(),
    onResetFilters: vi.fn(),
    onSearchQueryChange: vi.fn(),
    onSearchFieldChange: vi.fn(),
    onSetSort: vi.fn(),
  };
  render(SidebarControls, {
    props: {
      searchFields: searchFieldOptions("library", mode, tab, tmdbConfigured),
      placeholder: searchPlaceholder(mode, tab, searchField, 3),
      sortFields: sortMenu(mode === "collections" ? "collections" : "library"),
      filtersOpen: false,
      activeFilters: 0,
      searchQuery: "",
      searchField,
      sortField: "title",
      sortDir: "asc",
      ...handlers,
      ...rest,
    },
  });
  return handlers;
}

describe("SidebarControls menus", () => {
  it("clears only the search text and returns focus to the search input", async () => {
    const { onSearchQueryChange, onSearchFieldChange } = renderControls({
      searchField: "studio",
      searchQuery: "A24",
    });

    await fireEvent.click(screen.getByRole("button", { name: "Clear search" }));

    expect(onSearchQueryChange).toHaveBeenCalledWith("");
    expect(onSearchFieldChange).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox", { name: "Search sidebar" })).toHaveFocus();
  });

  it("hides the clear button when the selected search field has no text", () => {
    renderControls({ searchField: "studio" });

    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("sorts by the field chosen, in the order that suits it", async () => {
    const { onSetSort } = renderControls({ sortField: "year", sortDir: "desc" });
    await fireEvent.click(screen.getByRole("combobox", { name: "Choose sort order" }));
    expect(screen.getByRole("option", { selected: true })).toHaveTextContent("Year");

    await fireEvent.click(screen.getByRole("option", { name: "Last matched" }));
    expect(onSetSort).toHaveBeenCalledWith("last_matched_at", "desc");
    expect(screen.queryByRole("listbox")).toBeNull();
  });

  it("moves on to the search box once a field to search is chosen, the same one too", async () => {
    const { onSearchFieldChange } = renderControls({ searchQuery: "Alien" });
    const button = screen.getByRole("combobox", { name: "Choose search field" });
    const input = screen.getByRole("textbox", { name: "Search sidebar" });

    await fireEvent.click(button);
    await fireEvent.click(screen.getByRole("option", { name: "Title" }));
    expect(input).toHaveFocus();
    expect(onSearchFieldChange).not.toHaveBeenCalled();

    input.blur();
    await fireEvent.click(button);
    await fireEvent.click(screen.getByRole("option", { name: "Studio" }));
    expect(input).toHaveFocus();
    expect(onSearchFieldChange).toHaveBeenCalledWith("studio");
  });

  it("offers ID and YouTube search on both tabs and director search on movies only", async () => {
    renderControls({ tab: "show", searchField: "youtube" });

    expect(screen.getByRole("textbox", { name: "Search sidebar" })).toHaveAttribute(
      "placeholder",
      "Search YouTube...",
    );
    await fireEvent.click(screen.getByRole("combobox", { name: "Choose search field" }));
    expect(screen.getAllByRole("option").map((option) => option.textContent.trim())).toEqual([
      "Title",
      "Studio",
      "Year",
      "TMDB, TVDB or IMDb ID",
      "YouTube link, ID or title",
    ]);
  });

  it("counts active filters and resets them in one click", async () => {
    const { onResetFilters } = renderControls({ activeFilters: 2 });
    expect(screen.getByRole("button", { name: "Open filters" })).toHaveAttribute(
      "title",
      "Filters (2 active)",
    );
    await fireEvent.click(screen.getByRole("button", { name: "Reset filters" }));
    expect(onResetFilters).toHaveBeenCalledOnce();
  });

  it("marks a chosen search field by colour only, leaving the hint to name it", () => {
    renderControls({ searchField: "studio" });

    const button = screen.getByRole("combobox", { name: "Choose search field" });
    expect(button).toHaveClass("accented");
    expect(button).toHaveTextContent("");
    expect(screen.getByRole("textbox", { name: "Search sidebar" })).toHaveAttribute(
      "placeholder",
      "Search studios...",
    );
  });

  it("searches and sorts collections by their own fields", async () => {
    const { onSetSort } = renderControls({ mode: "collections" });

    expect(screen.getByRole("textbox", { name: "Search sidebar" })).toHaveAttribute(
      "placeholder",
      "Search 3 collections...",
    );
    await fireEvent.click(screen.getByRole("combobox", { name: "Choose search field" }));
    expect(screen.getAllByRole("option").map((option) => option.textContent.trim())).toEqual([
      "Title or TMDB collection ID",
      "Group",
      "YouTube link, ID or title",
    ]);
    await fireEvent.pointerDown(document.body);
    await fireEvent.click(screen.getByRole("combobox", { name: "Choose sort order" }));
    await fireEvent.click(screen.getByRole("option", { name: "Number of items" }));
    expect(onSetSort).toHaveBeenCalledWith("child_count", "desc");
  });

  it("focuses the search input on / or Ctrl+K shortcut", async () => {
    renderControls();
    const input = screen.getByRole("textbox", { name: "Search sidebar" });

    // The sort button keeps focus after a choice; / is no option's first letter.
    await fireEvent.keyDown(screen.getByRole("combobox", { name: "Choose sort order" }), {
      key: "/",
    });
    expect(input).toHaveFocus();

    input.blur();
    expect(input).not.toHaveFocus();

    await fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(input).toHaveFocus();
  });

  it("turns the order round when the field sorted by is chosen again", async () => {
    const { onSetSort } = renderControls({ sortField: "year", sortDir: "asc" });
    const button = screen.getByRole("combobox", { name: "Choose sort order" });
    expect(button).toHaveTextContent("Year");
    await fireEvent.click(button);
    expect(screen.getByText("Ascending")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("option", { name: /Year/ }));
    expect(onSetSort).toHaveBeenCalledWith("year", "desc");
  });

  it("sorts ascending again from descending", async () => {
    const { onSetSort } = renderControls({ sortField: "year", sortDir: "desc" });
    await fireEvent.click(screen.getByRole("combobox", { name: "Choose sort order" }));
    await fireEvent.click(screen.getByRole("option", { name: /Year/ }));
    expect(onSetSort).toHaveBeenCalledWith("year", "asc");
  });

  it("leaves / to an open list and the field being typed in, and other keys to the page", async () => {
    renderControls();
    const sort = screen.getByRole("combobox", { name: "Choose sort order" });
    await fireEvent.click(sort);
    expect(await fireEvent.keyDown(sort, { key: "/" })).toBe(false);
    expect(screen.getByRole("textbox", { name: "Search sidebar" })).not.toHaveFocus();
    await fireEvent.click(sort);

    const input = screen.getByRole("textbox", { name: "Search sidebar" });
    input.focus();

    expect(await fireEvent.keyDown(input, { key: "/" })).toBe(true);
    expect(await fireEvent.keyDown(document.body, { key: "x" })).toBe(true);
  });

  it("leaves the shortcut to the browser while the sidebar cannot take focus", async () => {
    renderControls();
    const input = screen.getByRole<HTMLInputElement>("textbox", { name: "Search sidebar" });
    vi.spyOn(input, "focus").mockImplementation(() => {});

    expect(await fireEvent.keyDown(document.body, { key: "/" })).toBe(true);
  });
});
