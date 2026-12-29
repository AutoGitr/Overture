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
import { goToCollection, navigate } from "../../../../lib/router/routes";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { collectionDetail as collection, withAsset } from "../../../helpers/fixtures";
import { answerConfirmation } from "../../../helpers/notifications";
import { renderWithQueryClient } from "../../../helpers/render";

const {
  removeAssets,
  getCollectionJob,
  getRemovalOptions,
  searchYoutube,
  setCollectionMonitored,
  setCollectionTheme,
  trackQueued,
} = vi.hoisted(() => ({
  removeAssets: vi.fn(),
  getCollectionJob: vi.fn(),
  getRemovalOptions: vi.fn(),
  searchYoutube: vi.fn(),
  setCollectionMonitored: vi.fn(),
  setCollectionTheme: vi.fn(),
  trackQueued: vi.fn(),
}));

vi.mock("../../../../generated/rest/sdk.gen", () => ({
  getRemovalOptions,
  removeAssets,
  searchYoutube,
  setCollectionMonitored,
  setCollectionTheme,
}));
vi.mock("../../../../lib/stores/downloadState.svelte", async (importOriginal) => ({
  ...(await importOriginal()),
  downloadState: { getCollectionJob, trackQueued },
}));

const starWars = collection({ id: 1, title: "Star Wars" });
let shown: CollectionDetail = starWars;

function show(coll: CollectionDetail) {
  shown = coll;
}

function renderPanel() {
  goToCollection(shown, "theme");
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

function toasts() {
  return notificationState.toasts.map((toast) => toast.message);
}

describe("CollectionThemePanel theme state", () => {
  beforeEach(() => {
    queryClient.clear();
    vi.resetAllMocks();
    searchYoutube.mockResolvedValue({ results: [] });
  });

  it("shows a running theme job's progress and holds other changes", async () => {
    getCollectionJob.mockReturnValue({
      status: "running",
      stage: "downloading",
      step: 2,
      steps: 4,
      percent: 41.6,
    });
    show(withAsset(starWars, "theme", { status: "complete", youtube_id: "abc12345678" }));

    renderPanel();

    expect(await screen.findByText("Theme job running: Downloading 2/4")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Clear theme" })).toBeDisabled();
  });

  it("removes the theme from the media server once confirmed", async () => {
    getRemovalOptions.mockResolvedValue({
      forget: { count: 1 },
      delete_file: { count: 0, unavailable: "Plex keeps collection themes itself" },
      delete_from_server: { count: 1 },
    });
    removeAssets.mockResolvedValue({ ids: [1], errors: {} });
    show(withAsset(starWars, "theme", { status: "complete", youtube_id: "abc12345678" }));
    await renderPage();

    await fireEvent.click(await screen.findByRole("button", { name: "Clear theme" }));
    expect(
      (await answerConfirmation(true, undefined, ["Delete from the media server"])).title,
    ).toBe("Remove the collection theme?");

    await waitFor(() =>
      expect(removeAssets).toHaveBeenCalledWith(
        expect.objectContaining({
          body: {
            target: { asset: "theme", collection_ids: [1] },
            removal: { forget: true, delete_file: false, delete_from_server: true },
          },
        }),
      ),
    );
  });

  it("toggles monitoring with the server's answer and reports a failure", async () => {
    setCollectionMonitored.mockResolvedValueOnce({ monitored: false });
    show({ ...starWars, monitored: true });
    await renderPage();

    await fireEvent.click(await screen.findByTitle("Monitored - click to unmonitor"));

    const unmonitored = await screen.findByTitle("Unmonitored - click to monitor");
    expect(setCollectionMonitored).toHaveBeenCalledWith(
      expect.objectContaining({ body: { monitored: false } }),
    );

    setCollectionMonitored.mockRejectedValueOnce(new ApiError("Server unreachable", 503));
    await fireEvent.click(unmonitored);

    await waitFor(() => expect(toasts()).toContain("Server unreachable"));
    expect(unmonitored).toBeInTheDocument();
  });

  it("reports a theme the server refused and allows another choice", async () => {
    setCollectionTheme.mockRejectedValue(new ApiError("Video unavailable", 422));
    show(starWars);
    renderPanel();
    const input = await screen.findByLabelText("Search collection themes");

    await fireEvent.input(input, { target: { value: "https://youtu.be/abc12345678" } });
    await fireEvent.click(screen.getByRole("button", { name: "Select" }));

    await waitFor(() => expect(toasts()).toContain("Video unavailable"));
    expect(trackQueued).not.toHaveBeenCalled();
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
      expect(trackQueued).toHaveBeenCalledWith("job-1", {
        asset: "theme",
        collection_id: 1,
        title: "Star Wars",
      }),
    );
    expect(setCollectionTheme).toHaveBeenCalledWith(
      expect.objectContaining({
        path: { collection_id: 1 },
        body: { youtube_id: "abc12345678" },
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
            delivered: false,
            present: false,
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
