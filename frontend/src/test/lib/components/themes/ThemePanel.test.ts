import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import DetailPanel from "../../../../lib/components/detail/DetailPanel.svelte";
import ThemePanel from "../../../../lib/components/themes/ThemePanel.svelte";
import type { DetailSubject } from "../../../../lib/features/detailSubject";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import type { DownloadEvent } from "../../../../generated/rest/types.gen";
import { storeCatalogStatus } from "../../../helpers/catalog";
import { heldRoute, mockFetchRoutes, sent, type FetchCall } from "../../../helpers/fetch";
import {
  appSettings,
  catalogStatus,
  itemDownload,
  itemSubject,
  mediaItem,
  mediaSummary,
  themeSearchResult,
  tmdbPreview,
} from "../../../helpers/fixtures";
import { toastMessages } from "../../../helpers/notifications";
import { renderWithQueryClient } from "../../../helpers/render";

const ITEM = mediaItem({ id: 1, title: "Alien" });
const MATRIX = tmdbPreview({ media_type: "movie", tmdb_id: 603, title: "The Matrix", year: 1999 });
const THEME = "/api/library/items/1/theme";
const found = { results: [themeSearchResult({ id: "abcDEF123_4", title: "Main theme" })] };

const refused = (detail: string) => Response.json({ detail }, { status: 400 });
const selection = (jobId: string | null, item = ITEM) => ({
  selection: { job_id: jobId, status: jobId ? "enqueued" : "selected" },
  item,
});

/** The theme panel of *subject*, whose searches find one theme. */
function open(routes: Record<string, unknown>, subject: DetailSubject = itemSubject(ITEM)) {
  const api = mockFetchRoutes({
    "/api/themes/search": found,
    [THEME]: selection("theme-job"),
    ...routes,
  });
  return { ...api, ...renderWithQueryClient(ThemePanel, { subject }) };
}

/** What each search asked YouTube for. */
function searches(calls: FetchCall[]) {
  return calls
    .filter((call) => call.url.startsWith("/api/themes/search"))
    .map((call) => new URL(call.url, location.origin).searchParams);
}

describe("ThemePanel", () => {
  beforeEach(async () => {
    queryClient.clear();
    downloadState.replaceSnapshot([]);
    settingsState.load(
      appSettings({ auto_search_themes: true, theme_search_format: "{title} {year} theme" }),
    );
    storeCatalogStatus(catalogStatus());
    await navigate("/movies/:itemSlug/themes", { params: { itemSlug: "1-alien" } });
  });

  it("announces a search failure and clears it when the next search succeeds", async () => {
    let down = true;
    open({
      "/api/themes/search": () => (down ? refused("Bad search") : Response.json({ results: [] })),
    });
    expect(await screen.findByRole("alert")).toHaveTextContent("Bad search");
    expect(screen.queryByText(/No themes found/)).not.toBeInTheDocument();
    down = false;
    await fireEvent.input(screen.getByLabelText("Search themes"), {
      target: { value: "Alien soundtrack" },
    });
    await fireEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("status")).toHaveTextContent("No themes found");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each([
    { primary: null, secondary: "secondary12", current: null, choices: ["secondary12"] },
    {
      primary: "primary_123",
      secondary: "secondary12",
      current: null,
      choices: ["primary_123", "secondary12"],
    },
    { primary: "primary_123", secondary: "primary_123", current: null, choices: ["primary_123"] },
    {
      primary: "primary_123",
      secondary: "secondary12",
      current: "secondary12",
      choices: ["primary_123"],
    },
    {
      primary: "primary_123",
      secondary: "secondary12",
      current: "primary_123",
      choices: ["secondary12"],
    },
  ])(
    "offers distinct, unselected catalog themes in the unified grid: $primary / $secondary / $current",
    async ({ primary, secondary, current, choices }) => {
      const item = mediaItem({
        id: 1,
        assets: { theme: { youtube_id: current } },
        youtube_id_overturedb: primary,
        youtube_id_themerrdb: secondary,
      });
      const { calls } = open({ "/api/themes/search": { results: [] } }, itemSubject(item));

      const buttons = await screen.findAllByRole("button", { name: "Select" });
      expect(buttons).toHaveLength(choices.length);
      for (const id of choices) {
        expect(document.querySelector(`iframe[src*="${CSS.escape(id)}"]`)).toBeInTheDocument();
      }
      await fireEvent.click(buttons[choices.length - 1]!);
      await waitFor(() => expect(sent(calls, THEME)).toEqual({ youtube_id: choices.at(-1) }));

      storeCatalogStatus(catalogStatus({ enabled: false }));
      await waitFor(() =>
        expect(screen.queryByRole("button", { name: "Select" })).not.toBeInTheDocument(),
      );
    },
  );

  it("asks YouTube about catalog themes apart from the search, which runs only once", async () => {
    const item = mediaItem({ id: 1, title: "Alien", youtube_id_overturedb: "overture_yt" });
    const { calls } = open({}, itemSubject(item));
    await waitFor(() =>
      expect(searches(calls).map((asked) => asked.get("video_ids"))).toContain("overture_yt"),
    );
    expect(searches(calls).filter((asked) => asked.has("query"))).toHaveLength(1);
  });

  it("shows a title OvertureDB flags as having no theme, and leaves the flag to OvertureDB", () => {
    open({}, itemSubject(mediaItem({ id: 1, assets: { theme: { needed: false } } })));
    expect(screen.getByRole("status", { name: "" })).toHaveTextContent("No theme (OvertureDB)");
    expect(screen.queryByRole("button", { name: "No theme" })).toBeNull();
  });

  it("keeps search results available when a download fails and permits retry", async () => {
    let down = true;
    open({
      [THEME]: () => (down ? refused("Download unavailable") : Response.json(selection("job"))),
    });
    const select = await screen.findByRole("button", { name: "Select" });
    await fireEvent.click(select);
    expect(await screen.findByRole("alert")).toHaveTextContent("Download unavailable");
    expect(screen.getByText("Main theme")).toBeVisible();
    expect(select).toBeEnabled();

    down = false;
    await fireEvent.click(select);
    await waitFor(() =>
      expect(downloadState.getJobsForItem(1)).toMatchObject([{ job_id: "job", asset: "theme" }]),
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("selects the video a link names, without searching for it", async () => {
    const { calls } = open({ "/api/themes/search": { results: [] } });
    expect(await screen.findByRole("button", { name: "Search" })).toBeInTheDocument();
    const input = screen.getByLabelText("Search themes");
    for (const [text, action, other] of [
      ["https://www.youtube.com/watch?v=abc12345678", "Select", "Search"],
      ["Alien original soundtrack", "Search", "Select"],
      ["https://youtu.be/abc12345678", "Select", "Search"],
    ] as const) {
      await fireEvent.input(input, { target: { value: text } });
      expect(screen.getByRole("button", { name: action })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: other })).not.toBeInTheDocument();
    }
    const searched = searches(calls).length;
    await fireEvent.click(screen.getByRole("button", { name: "Select" }));

    await waitFor(() => expect(sent(calls, THEME)).toEqual({ youtube_id: "abc12345678" }));
    expect(searches(calls)).toHaveLength(searched);
  });

  it("shows how far the title's theme has come, and why it stopped", async () => {
    const download = (status: "started" | "failed"): DownloadEvent => {
      const event = itemDownload("a", 1, status);
      return { ...event, target: { ...event.target, asset: "theme" } };
    };
    downloadState.apply(download("started"));
    const { container } = open({});
    expect(container.querySelector(".animate-spin")).toBeInTheDocument();
    const select = await screen.findByRole("button", { name: /^Select/ });
    expect(select).toBeDisabled();

    downloadState.apply(download("failed"));
    await waitFor(() =>
      expect(container.querySelector(".download-progress-box")).toHaveClass("error"),
    );
    expect(container.querySelector(":scope .download-progress-box .animate-spin")).toBeNull();
    expect(select).toBeEnabled();
  });

  it("selects one theme at a time, and records it for a title without a folder", async () => {
    const held = heldRoute();
    const { calls } = open({ [THEME]: held.route });
    const select = await screen.findByRole("button", { name: /^Select/ });
    void fireEvent.click(select);
    void fireEvent.click(select);
    await waitFor(() => expect(select).toBeDisabled());
    held.answer(selection(null));

    await waitFor(() => expect(select).toBeEnabled());
    expect(calls.filter((call) => call.url === THEME)).toHaveLength(1);
    expect(downloadState.getJobsForItem(1)).toEqual([]);
  });

  it("has nothing to search for until the title has loaded", () => {
    open({}, { kind: "item", shown: mediaSummary(), item: null });
    expect(screen.queryByLabelText("Search themes")).toBeNull();
  });

  it("searches for a TMDB title by name and stores it with its first theme", async () => {
    await navigate("/movies/tmdb-603-the-matrix/themes" as "/movies");
    const stored = mediaItem({ id: 9, title: "The Matrix" });
    const { calls } = open(
      { "/api/tmdb/movie/603/theme": selection(null, stored) },
      { kind: "tmdb", preview: MATRIX },
    );
    await fireEvent.click(await screen.findByRole("button", { name: "Select" }));

    await expect.poll(() => route.pathname).toBe("/movies/9-the-matrix/themes");
    expect(searches(calls)[0]?.get("query")).toBe("The Matrix 1999 theme");
    expect(sent(calls, "/theme")).toEqual({ youtube_id: "abcDEF123_4" });
  });

  it("says when a TMDB title cannot take the theme", async () => {
    open(
      { "/api/tmdb/movie/603/theme": () => refused("TMDB no longer lists it") },
      { kind: "tmdb", preview: MATRIX },
    );
    await fireEvent.click(await screen.findByRole("button", { name: /^Select/ }));
    await waitFor(() => expect(toastMessages()).toContain("TMDB no longer lists it"));
  });

  it("searches again for a show with the same TMDB ID as the previous movie", async () => {
    const { calls } = mockFetchRoutes({ "/api/themes/search": found });
    const view = renderWithQueryClient(DetailPanel, {
      subject: { kind: "tmdb", preview: MATRIX },
      view: "theme",
    });
    await screen.findByText("Main theme");
    const preview = { ...MATRIX, media_type: "show" as const, title: "Different show" };
    await view.rerender({ subject: { kind: "tmdb", preview }, view: "theme" });

    await waitFor(() =>
      expect(searches(calls).at(-1)?.get("query")).toBe("Different show 1999 theme"),
    );
    expect(screen.getByLabelText("Search themes")).toHaveValue("Different show 1999 theme");
  });
});
