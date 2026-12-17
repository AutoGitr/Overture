import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import { getCatalogStatusOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import type { DownloadJobEvent } from "../../../../generated/rest/types.gen";
import ThemePanel from "../../../../lib/components/themes/ThemePanel.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate } from "../../../../lib/router/routes";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { heldRoute, mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import {
  appSettings,
  catalogStatus,
  itemDownload,
  mediaItem,
  themeSearchResult,
} from "../../../helpers/fixtures";
import { toastMessages } from "../../../helpers/notifications";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const item = mediaItem({ id: 1, title: "Alien" });
const preview = {
  media_type: "movie",
  tmdb_id: 603,
  title: "The Matrix",
  year: 1999,
  tvdb_id: null,
  imdb_id: null,
  poster_url: null,
  poster_preview_url: null,
  background_url: null,
  existing_item_id: null,
  seasons: [],
} as const;
const results = { results: [themeSearchResult({ id: "abcDEF123_4", title: "Main theme" })] };

describe("ThemePanel downloads", () => {
  beforeEach(async () => {
    queryClient.clear();
    downloadState.replaceSnapshot([]);
    settingsState.load(appSettings({ auto_search_themes: true }));
    await navigate("/movies/:itemSlug/themes", { params: { itemSlug: "1-alien" } });
  });

  it("shows how far the title's theme has come, and why it stopped", async () => {
    mockFetchRoutes({ "/api/themes/search": results });
    const download = (status: "started" | "failed") => {
      const event = itemDownload("a", 1, status);
      return {
        ...event,
        job: { ...event.job, target: { ...event.job.target, job_type: "theme" } },
      };
    };
    downloadState.handleStarted(download("started") as DownloadJobEvent);
    const { container } = renderWithQueryClient(ThemePanel, { item });
    expect(container.querySelector(".animate-spin")).toBeInTheDocument();
    const select = await screen.findByRole("button", { name: /^Select/ });
    expect(select).toBeDisabled();

    downloadState.handleFailed(download("failed") as DownloadJobEvent);
    await waitFor(() =>
      expect(container.querySelector(".download-progress-box")).toHaveClass("error"),
    );
    expect(container.querySelector(":scope .download-progress-box .animate-spin")).toBeNull();
    expect(select).toBeEnabled();
  });

  it("selects one theme at a time, and records it for a title without a folder", async () => {
    const held = heldRoute();
    const { calls } = mockFetchRoutes({
      "/api/themes/search": results,
      "/api/library/items/1/theme": held.route,
    });
    renderWithQueryClient(ThemePanel, { item });
    const select = await screen.findByRole("button", { name: /^Select/ });
    void fireEvent.click(select);
    void fireEvent.click(select);
    await waitFor(() => expect(select).toBeDisabled());
    held.answer({ selection: { job_id: null, status: "selected" }, item });

    await waitFor(() => expect(select).toBeEnabled());
    expect(calls.filter((call) => call.url === "/api/library/items/1/theme")).toHaveLength(1);
    expect(downloadState.getJobsForItem(1)).toEqual([]);
  });

  it("says when a TMDB title cannot take the theme", async () => {
    mockFetchRoutes({
      "/api/themes/search": results,
      "/api/tmdb/movie/603/theme": () =>
        Response.json({ detail: "TMDB no longer lists it" }, { status: 404 }),
    });
    renderWithQueryClient(ThemePanel, { preview: { ...preview, seasons: [] } });
    await fireEvent.click(await screen.findByRole("button", { name: /^Select/ }));
    await waitFor(() => expect(toastMessages()).toContain("TMDB no longer lists it"));
  });

  it("offers to ask OvertureDB again", async () => {
    queryClient.setQueryData(getCatalogStatusOptions().queryKey, catalogStatus());
    const outage = mockOutage({
      "/api/themes/search": results,
      "/api/catalog/items/1/sources": { found: false, item: null, seasons: [] },
    });
    renderWithQueryClient(ThemePanel, { item });
    await screen.findByRole("button", { name: "Retry OvertureDB theme" });
    outage.restore();
    await retryEach("OvertureDB theme");
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Retry OvertureDB theme" })).toBeNull(),
    );
  });

  it("has nothing to search for until the title has loaded", () => {
    mockFetchRoutes({});
    renderWithQueryClient(ThemePanel);
    expect(screen.queryByLabelText("Search themes")).toBeNull();
  });
});
