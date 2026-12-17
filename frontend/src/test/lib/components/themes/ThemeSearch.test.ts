import { cleanup, fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ThemeSearchResult } from "../../../../generated/rest/types.gen";
import ThemeSearch from "../../../../lib/components/themes/ThemeSearch.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { type FetchCall, mockFetchRoutes, heldRoute } from "../../../helpers/fetch";
import { appSettings, themeSearchResult } from "../../../helpers/fixtures";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

function renderSearch(overrides: Record<string, unknown> = {}) {
  const onselect = vi.fn(async () => true);
  renderWithQueryClient(ThemeSearch, {
    label: "Search themes",
    initialQuery: "Alien theme",
    videoIds: [],
    present: (results: ThemeSearchResult[]) => results.map((result) => ({ ...result, badges: [] })),
    onselect,
    ...overrides,
  });
  return { onselect, input: screen.getByRole("textbox", { name: "Search themes" }) };
}

/** What each search asked YouTube for, in order. */
const searches = (calls: FetchCall[]) =>
  calls.map((call) => new URL(call.url, location.origin).searchParams.get("query"));

describe("ThemeSearch", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings({ auto_search_themes: false }));
  });

  it("waits for a search without Auto-search, then repeats it when asked again", async () => {
    const { calls } = mockFetchRoutes({ "/api/themes/search": { results: [] } });
    const { input } = renderSearch();
    await fireEvent.keyDown(input, { key: "a" });
    expect(calls).toHaveLength(0);

    await fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByText(/No themes found/)).toBeInTheDocument();
    await fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() => expect(searches(calls)).toEqual(["Alien theme", "Alien theme"]));
  });

  it("asks nothing for an empty search, or while a theme is being selected", async () => {
    const { calls } = mockFetchRoutes({ "/api/themes/search": { results: [] } });
    const { input } = renderSearch({ busy: true });
    await fireEvent.keyDown(input, { key: "Enter" });
    await fireEvent.input(input, { target: { value: " " } });
    await fireEvent.keyDown(input, { key: "Enter" });
    expect(calls).toHaveLength(0);
  });

  it("searches again after a failure, and selects a result", async () => {
    let down = true;
    mockFetchRoutes({
      "/api/themes/search": () =>
        down
          ? Response.json({ detail: "YouTube is away" }, { status: 400 })
          : Response.json({ results: [themeSearchResult({ id: "abc123_DEF0" })] }),
    });
    const { input, onselect } = renderSearch();
    await fireEvent.keyDown(input, { key: "Enter" });
    await screen.findByRole("button", { name: "Retry Theme search" });
    down = false;
    await retryEach("Theme search");

    await fireEvent.click(await screen.findByRole("button", { name: "Select" }));

    expect(onselect).toHaveBeenCalledWith("abc123_DEF0");
  });

  it("says what it waits for: a search, or the video a link names", async () => {
    const held = heldRoute();
    mockFetchRoutes({ "/api/themes/search": held.route });
    const { input } = renderSearch();
    await fireEvent.keyDown(input, { key: "Enter" });
    expect(await screen.findByRole("button", { name: "Searching..." })).toBeInTheDocument();
    cleanup();

    const linked = renderSearch({ busy: true });
    await fireEvent.input(linked.input, {
      target: { value: "https://www.youtube.com/watch?v=abc12345678" },
    });
    expect(await screen.findByRole("button", { name: "Selecting..." })).toBeInTheDocument();
  });
});
