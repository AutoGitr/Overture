import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  getCollectionOptions,
  listCollectionsOptions,
} from "../../../../generated/rest/@tanstack/svelte-query.gen";
import type { CollectionDetail } from "../../../../generated/rest/types.gen";
import CollectionManager from "../../../../lib/components/collections/CollectionManager.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { ApiError } from "../../../../lib/rest/transport";
import CollectionPage from "../../../../lib/router/pages/CollectionPage.svelte";
import { goToCollectionView, navigate } from "../../../../lib/router/routes";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { asset, collectionDetail as collection, withAsset } from "../../../helpers/fixtures";
import { answerConfirmation } from "../../../helpers/notifications";
import { renderWithQueryClient } from "../../../helpers/render";

const {
  deleteCollectionTheme,
  getCollectionJob,
  getRemovalOptions,
  searchYoutube,
  setCollectionMonitored,
  setCollectionTheme,
  trackQueuedCollectionJob,
} = vi.hoisted(() => ({
  deleteCollectionTheme: vi.fn(),
  getCollectionJob: vi.fn(),
  getRemovalOptions: vi.fn(),
  searchYoutube: vi.fn(),
  setCollectionMonitored: vi.fn(),
  setCollectionTheme: vi.fn(),
  trackQueuedCollectionJob: vi.fn(),
}));

vi.mock("../../../../generated/rest/sdk.gen", () => ({
  getRemovalOptions,
  removeCollectionTheme: deleteCollectionTheme,
  searchYoutube,
  setCollectionMonitored,
  setCollectionTheme,
}));
vi.mock("../../../../lib/stores/downloadState.svelte", async (importOriginal) => ({
  ...(await importOriginal()),
  downloadState: { getCollectionJob, trackQueuedCollectionJob },
}));

const starWars = collection({ id: 1, title: "Star Wars" });
let shown: CollectionDetail = starWars;

function show(coll: CollectionDetail) {
  shown = coll;
}

function renderPanel() {
  goToCollectionView(shown, "themes");
  return renderWithQueryClient(CollectionManager, {
    collection: shown,
    detail: shown,
    libraryItems: [],
    groups: [],
    libraries: [],
  });
}

/** The panel as its route shows it, following the cached collections list. */
async function renderPage() {
  queryClient.setQueryData(listCollectionsOptions().queryKey, [shown]);
  queryClient.setQueryData(
    getCollectionOptions({ path: { collection_id: shown.id } }).queryKey,
    shown,
  );
  await navigate("/collections/:collectionSlug/themes", {
    params: { collectionSlug: String(shown.id) },
  });
  return renderWithQueryClient(CollectionPage);
}

function cachedCollection() {
  return queryClient.getQueryData<CollectionDetail[]>(listCollectionsOptions().queryKey)?.[0];
}

function toasts() {
  return notificationState.toasts.map((toast) => toast.message);
}

describe("CollectionThemePanel search", () => {
  beforeEach(() => {
    queryClient.clear();
    show(collection({ id: 1, title: "Star Wars" }));
    vi.resetAllMocks();
    searchYoutube.mockResolvedValue({ results: [] });
    setCollectionTheme.mockResolvedValue({ job_id: "col-theme-job" });
  });

  it("switches search button label to Select when input is a YouTube URL and selects directly on click", async () => {
    renderPanel();

    // Wait for the initial automatic search to settle
    expect(await screen.findByRole("button", { name: "Search" })).toBeInTheDocument();
    const input = screen.getByLabelText("Search collection themes");

    await fireEvent.input(input, {
      target: { value: "https://www.youtube.com/watch?v=abc12345678" },
    });
    expect(screen.getByRole("button", { name: "Select" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Search" })).not.toBeInTheDocument();

    await fireEvent.input(input, {
      target: { value: "Star Wars theme music" },
    });
    expect(screen.getByRole("button", { name: "Search" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Select" })).not.toBeInTheDocument();

    await fireEvent.input(input, {
      target: { value: "https://youtu.be/abc12345678" },
    });
    const selectBtn = screen.getByRole("button", { name: "Select" });
    expect(selectBtn).toBeInTheDocument();

    searchYoutube.mockClear();
    await fireEvent.click(selectBtn);

    await waitFor(() => {
      expect(setCollectionTheme).toHaveBeenCalledWith(
        expect.objectContaining({
          path: { collection_id: 1 },
          body: { youtube_id: "abc12345678" },
        }),
      );
    });
    expect(searchYoutube).not.toHaveBeenCalled();
  });
});

describe("CollectionThemePanel theme state", () => {
  beforeEach(() => {
    queryClient.clear();
    vi.resetAllMocks();
    searchYoutube.mockResolvedValue({ results: [] });
  });

  it("shows no facts about an assigned theme", () => {
    show(withAsset(starWars, "theme", { status: "complete", youtube_id: "abc12345678" }));

    renderPanel();

    expect(screen.queryByRole("link", { name: /youtu\.be\/abc12345678/ })).not.toBeInTheDocument();
    expect(screen.queryByText("Theme assigned")).not.toBeInTheDocument();
  });

  it("shows a running theme job's progress and holds other changes", () => {
    getCollectionJob.mockReturnValue({
      status: "running",
      stage: "downloading",
      step: 2,
      steps: 4,
      percent: 41.6,
    });
    show(withAsset(starWars, "theme", { status: "complete", youtube_id: "abc12345678" }));

    renderPanel();

    expect(screen.getByText("Theme job running: Downloading 2/4")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear theme" })).toBeDisabled();
  });

  it("removes the theme from the media server once confirmed", async () => {
    getRemovalOptions.mockResolvedValue({
      forget: { count: 1 },
      delete_file: { count: 0, unavailable: "Plex keeps collection themes itself" },
      delete_from_server: { count: 1 },
    });
    deleteCollectionTheme.mockResolvedValue({ status: "ok", theme: asset("theme") });
    show(withAsset(starWars, "theme", { status: "complete", youtube_id: "abc12345678" }));
    await renderPage();

    await fireEvent.click(await screen.findByRole("button", { name: "Clear theme" }));
    expect(
      (await answerConfirmation(true, undefined, ["Delete from the media server"])).title,
    ).toBe("Remove the collection theme?");

    await waitFor(() =>
      expect(cachedCollection()?.assets.theme).toMatchObject({
        youtube_id: null,
        status: "missing",
      }),
    );
    expect(deleteCollectionTheme).toHaveBeenCalledWith(
      expect.objectContaining({
        path: { collection_id: 1 },
        query: { forget: true, delete_file: false, delete_from_server: true },
      }),
    );
  });

  it("toggles monitoring with the server's answer and reports a failure", async () => {
    setCollectionMonitored.mockResolvedValueOnce({ monitored: false });
    show({ ...starWars, monitored: true });
    await renderPage();

    await fireEvent.click(await screen.findByTitle("Monitored - click to unmonitor"));

    await waitFor(() => expect(cachedCollection()?.monitored).toBe(false));
    expect(setCollectionMonitored).toHaveBeenCalledWith(
      expect.objectContaining({ body: { monitored: false } }),
    );

    setCollectionMonitored.mockRejectedValueOnce(new ApiError("Server unreachable", 503));
    await fireEvent.click(screen.getByTitle("Unmonitored - click to monitor"));

    await waitFor(() => expect(toasts()).toContain("Server unreachable"));
    expect(cachedCollection()?.monitored).toBe(false);
  });

  it("reports a theme the server refused and allows another choice", async () => {
    setCollectionTheme.mockRejectedValue(new ApiError("Video unavailable", 422));
    show(starWars);
    renderPanel();
    const input = await screen.findByLabelText("Search collection themes");

    await fireEvent.input(input, { target: { value: "https://youtu.be/abc12345678" } });
    await fireEvent.click(screen.getByRole("button", { name: "Select" }));

    await waitFor(() => expect(toasts()).toContain("Video unavailable"));
    expect(trackQueuedCollectionJob).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Select" })).toBeEnabled();
  });

  it("tracks the chosen theme's download", async () => {
    setCollectionTheme.mockResolvedValue({ job_id: "job-1" });
    show(starWars);
    await renderPage();
    const input = await screen.findByLabelText("Search collection themes");

    await fireEvent.input(input, { target: { value: "https://youtu.be/abc12345678" } });
    await fireEvent.click(screen.getByRole("button", { name: "Select" }));
    await waitFor(() =>
      expect(trackQueuedCollectionJob).toHaveBeenCalledWith({
        jobId: "job-1",
        collectionId: 1,
        title: "Star Wars",
      }),
    );
  });

  it("offers to queue the chosen theme again while it is not delivered", async () => {
    show(
      withAsset(starWars, "theme", {
        status: "missing",
        youtube_id: "abc12345678",
        deliveries: [
          {
            server_id: 1,
            channel: "upload",
            required: true,
            delivered: false,
            present: false,
            checked_at: null,
          },
        ],
      }),
    );

    renderPanel();

    expect(await screen.findByRole("button", { name: "Requeue" })).toBeEnabled();
  });
});

describe("Jellyfin collection themes", () => {
  beforeEach(() => {
    queryClient.clear();
    vi.resetAllMocks();
    searchYoutube.mockResolvedValue({ results: [] });
  });
  it("offers catalog themes when Jellyfin's collection folder is writable", async () => {
    show(
      collection({
        theme_unavailable: null,
        youtube_id_overturedb: "overture123",
        youtube_id_themerrdb: "themerr12345",
      }),
    );
    renderPanel();
    expect(await screen.findByLabelText("Search collection themes")).toBeInTheDocument();
    expect(screen.getByText("OvertureDB", { selector: ".badge" })).toBeInTheDocument();
    expect(screen.getByText("ThemerrDB", { selector: ".badge" })).toBeInTheDocument();
  });
  it("shows the reason themes cannot be written", () => {
    show(collection({ theme_unavailable: "Set MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH" }));
    renderPanel();
    expect(screen.getByText("Set MEDIA_SERVER_JELLYFIN_COLLECTIONS_PATH")).toBeInTheDocument();
    expect(screen.queryByLabelText("Search collection themes")).toBeNull();
  });
});
