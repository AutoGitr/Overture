import { fireEvent, screen } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Coverage, StatsResponse } from "../../../generated/rest/types.gen";
import StatsPopup from "../../../lib/popups/StatsPopup.svelte";
import { queryClient } from "../../../lib/rest/queryClient";
import { ApiError } from "../../../lib/rest/transport";
import { uiState } from "../../../lib/stores/uiState.svelte";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import { appSettings } from "../../helpers/fixtures";
import { renderWithQueryClient } from "../../helpers/render";

const { getStats } = vi.hoisted(() => ({
  getStats: vi.fn(),
}));

vi.mock("../../../generated/rest/sdk.gen", () => ({
  getStats,
}));

/** Coverage as the backend reports it, its shares worked out from the counts. */
function coverage(total: number, local: number, matched: number, bytes: number): Coverage {
  const share = (part: number) => (total ? Math.round((part / total) * 1000) / 10 : 0);
  return {
    total,
    local_files: local,
    matched_files: matched,
    total_size_bytes: bytes,
    local_percentage: share(local),
    matched_percentage: share(matched),
    avg_size_bytes: local ? Math.round(bytes / local) : 0,
  };
}

const mockStats: StatsResponse = {
  library: {
    total_movies: 120,
    monitored_movies: 100,
    unmonitored_movies: 20,
    total_shows: 45,
    monitored_shows: 40,
    unmonitored_shows: 5,
    total_seasons: 180,
    seasons_with_episodes: 160,
    total_collections: 12,
    monitored_collections: 10,
  },
  art: {
    poster: coverage(165, 150, 140, 150_000_000),
    poster_movies: coverage(120, 110, 105, 110_000_000),
    poster_shows: coverage(45, 40, 35, 40_000_000),
    background: coverage(165, 140, 130, 280_000_000),
    background_movies: coverage(120, 105, 98, 210_000_000),
    background_shows: coverage(45, 35, 32, 70_000_000),
    season_poster: coverage(180, 160, 150, 80_000_000),
    collections: coverage(24, 20, 18, 4_000_000),
    overall: coverage(534, 470, 438, 514_000_000),
  },
  themes: {
    movies: coverage(120, 60, 55, 120_000_000),
    shows: coverage(45, 30, 28, 60_000_000),
    collections: coverage(12, 8, 7, 0),
    overall: coverage(177, 98, 90, 180_000_000),
  },
  database: {
    file_size_bytes: 15_728_640,
    wal_size_bytes: 4_194_304,
    total_size_bytes: 19_922_944,
    page_size: 4096,
    page_count: 3840,
    freelist_count: 120,
    free_size_bytes: 491_520,
    tables: [
      { table_name: "media_items", description: "Movies and TV shows", row_count: 165 },
      { table_name: "seasons", description: "Show seasons", row_count: 180 },
      { table_name: "media_item_art", description: "Poster and background slots", row_count: 330 },
      { table_name: "season_art", description: "Season poster slots", row_count: 180 },
      {
        table_name: "collection_themes",
        description: "Collection theme assignments",
        row_count: 12,
      },
    ],
  },
  backups: {
    total_backups: 3,
    total_size_bytes: 35_000_000,
    latest_backup_at: "2026-09-14T03:00:00Z",
  },
  image_cache: {
    original_files: 400,
    original_size_bytes: 60_000_000,
    thumb_files: 380,
    thumb_size_bytes: 9_000_000,
    total_size_bytes: 69_000_000,
  },
  storage: {
    artwork_size_bytes: 514_000_000,
    themes_size_bytes: 180_000_000,
    image_cache_size_bytes: 69_000_000,
    uploads_size_bytes: 4_000_000,
    database_size_bytes: 19_922_944,
    backups_size_bytes: 35_000_000,
    total_footprint_bytes: 821_922_944,
  },
  generated_at: "2026-09-15T12:00:00Z",
};

describe("StatsPopup", () => {
  beforeEach(() => {
    queryClient.clear();
    uiState.openPopupByName("stats");
    getStats.mockResolvedValue(mockStats);
  });

  it("renders statistics popup with overview tab by default", async () => {
    renderWithQueryClient(StatsPopup);

    expect(await screen.findByRole("heading", { name: "Statistics" })).toBeInTheDocument();
    expect(await screen.findByText("Total footprint")).toBeInTheDocument();
    expect(screen.getByText("Storage distribution")).toBeInTheDocument();
    expect(screen.getByText("Library breakdown")).toBeInTheDocument();
    expect(screen.getByText("120")).toBeInTheDocument(); // total movies
    expect(screen.getByText("45")).toBeInTheDocument(); // total shows
  });

  it("switches to artwork tab and displays art category breakdowns", async () => {
    renderWithQueryClient(StatsPopup);

    await fireEvent.click(await screen.findByRole("tab", { name: "Artwork" }));

    expect(screen.getByText("Overall artwork coverage")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Posters" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Backgrounds" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Season posters" })).toBeInTheDocument();
    expect(screen.getByText("150 / 165")).toBeInTheDocument(); // posters configured
  });

  it("switches to themes tab and displays theme category breakdowns", async () => {
    renderWithQueryClient(StatsPopup);

    await fireEvent.click(await screen.findByRole("tab", { name: "Themes" }));

    expect(screen.getByText("Overall theme coverage")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Movie themes" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "TV Show themes" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Collection themes" })).toBeInTheDocument();
    expect(screen.getByText("60 / 120")).toBeInTheDocument(); // movie themes configured
  });

  it("leaves collections out where no media server has them", async () => {
    getStats.mockResolvedValue({
      ...mockStats,
      library: { ...mockStats.library, total_collections: null, monitored_collections: null },
      themes: { ...mockStats.themes, collections: null },
    });
    settingsState.load(appSettings({ media_servers: [] }));
    renderWithQueryClient(StatsPopup);

    expect(await screen.findByText("No media server with collections")).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("tab", { name: "Themes" }));

    expect(screen.getByRole("heading", { name: "Movie themes" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Collection themes" })).not.toBeInTheDocument();
  });

  it("switches to database tab and displays engine metrics and tables", async () => {
    renderWithQueryClient(StatsPopup);

    await fireEvent.click(await screen.findByRole("tab", { name: "Database" }));

    expect(screen.getByText("SQLite Engine & Storage")).toBeInTheDocument();
    expect(screen.getByText("Database Tables (5)")).toBeInTheDocument();
    expect(screen.getByText("media_items")).toBeInTheDocument();
    expect(screen.getByText("seasons")).toBeInTheDocument();
    expect(screen.getByText("media_item_art")).toBeInTheDocument();
    expect(screen.getByText("Poster and background slots")).toBeInTheDocument();
    expect(screen.getByText("Backups")).toBeInTheDocument();
  });

  it("handles loading error and allows retry", async () => {
    getStats.mockRejectedValue(new ApiError("Stats unavailable", 403));
    renderWithQueryClient(StatsPopup);

    expect(await screen.findByRole("alert")).toHaveTextContent("Stats unavailable");

    getStats.mockResolvedValue(mockStats);
    await fireEvent.click(screen.getByRole("button", { name: "Retry statistics" }));

    expect(await screen.findByText("Total footprint")).toBeInTheDocument();
  });

  it("closes popup when close button is clicked", async () => {
    renderWithQueryClient(StatsPopup);

    await fireEvent.click(await screen.findByRole("button", { name: "Close" }));

    expect(uiState.openPopup).toBeNull();
  });

  it("reads the statistics again when asked, then closes from its header", async () => {
    renderWithQueryClient(StatsPopup);
    await screen.findByText("Total footprint");
    getStats.mockClear();

    await fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    expect(getStats).toHaveBeenCalledOnce();

    await fireEvent.click(screen.getByRole("button", { name: "Close popup" }));
    expect(uiState.openPopup).toBeNull();
  });

  it("describes an install that holds nothing yet", async () => {
    getStats.mockResolvedValue({
      ...mockStats,
      library: { ...mockStats.library, unmonitored_movies: 0, unmonitored_shows: 0 },
      art: { ...mockStats.art, collections: null },
      database: { ...mockStats.database, wal_size_bytes: 0 },
      backups: { total_backups: 0, total_size_bytes: 0, latest_backup_at: null },
      storage: Object.fromEntries(Object.keys(mockStats.storage).map((key) => [key, 0])),
    });
    renderWithQueryClient(StatsPopup);

    expect(await screen.findByText("Artwork (0.0%)")).toBeInTheDocument();
    expect(screen.queryByText(/unmonitored/)).toBeNull();
    await fireEvent.click(screen.getByRole("tab", { name: "Artwork" }));
    expect(screen.queryByRole("heading", { name: "Collection artwork" })).toBeNull();
    await fireEvent.click(screen.getByRole("tab", { name: "Database" }));
    expect(screen.queryByText("WAL File")).toBeNull();
    expect(screen.getByText("None")).toBeInTheDocument();
  });
});
