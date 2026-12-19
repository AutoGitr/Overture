import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { tick } from "svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MAX_IMAGE_BYTES } from "../../../../generated/settings";
import ArtSlotPanel from "../../../../lib/components/artwork/ArtSlotPanel.svelte";
import PasteArtButton from "../../../../lib/components/artwork/PasteArtButton.svelte";
import UploadArtButton from "../../../../lib/components/artwork/UploadArtButton.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate } from "../../../../lib/router/routes";
import { artPreviewState } from "../../../../lib/stores/artPreviewState.svelte";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import type { ArtSetSlot, ArtSetSummary } from "../../../../generated/rest/types.gen";
import { heldRoute, mockFetchRoutes, mockOutage } from "../../../helpers/fetch";
import { appSettings, artCandidate, artMatchResponse, mediaItem } from "../../../helpers/fixtures";
import { toastMessages } from "../../../helpers/notifications";
import { observeNear } from "../../../helpers/observers";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

// jsdom's own File does not let fetch read its bytes.
const uploadArt = vi.hoisted(() => vi.fn());
vi.mock("../../../../generated/rest/sdk.gen", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../generated/rest/sdk.gen")>()),
  uploadArt,
}));

const item = mediaItem({ id: 1, title: "Alien" });
const itemSlot = { kind: "item", artType: "poster", itemId: 1, seasonId: null } as const;
const tmdbSlot = {
  kind: "tmdb",
  artType: "poster",
  mediaType: "movie",
  tmdbId: 348,
  seasonNum: null,
} as const;
const collectionSlot = {
  kind: "collection",
  artType: "background",
  collectionId: 12,
  tmdbId: 10,
  contributedStyle: "individual",
} as const;
const selection = (jobId: string | null) => ({
  selection: { job_id: jobId, status: jobId ? "enqueued" : "selected" },
  item,
});
const image = new File(["jpeg"], "poster.jpg", { type: "image/jpeg" });
const files = (file: File) => ({ files: [file], types: ["Files"], getData: () => "" });

async function upload(file: File) {
  return fireEvent.change(document.querySelector("input[type=file]")!, {
    target: { files: [file] },
  });
}

const setSummary: ArtSetSummary = {
  kind: "collection",
  set_id: 5,
  title: "Alien Set",
  creator: "maker",
  language: "en",
  downloads: 1,
};

describe("ArtSlotPanel", () => {
  beforeEach(async () => {
    queryClient.clear();
    artPreviewState.reset();
    downloadState.replaceSnapshot([]);
    settingsState.load(appSettings({ auto_match_art: false }));
    await navigate("/movies/:itemSlug/art/:subtab", {
      params: { itemSlug: "1-alien", subtab: "poster" },
    });
  });

  it("matches a collection's art, and says when its choice cannot be saved", async () => {
    const { calls } = mockFetchRoutes({
      "/api/collections/12/art/background/sources": { sources: {} },
      "/api/collections/12/art/background/match": artMatchResponse({
        matches: [artCandidate({ width: 640, height: 360 })],
      }),
      "/api/collections/12/art/background": () =>
        Response.json({ detail: "No room left" }, { status: 400 }),
    });
    renderWithQueryClient(ArtSlotPanel, {
      slot: collectionSlot,
      item: null,
    });
    await fireEvent.click(await screen.findByRole("button", { name: /^Match background/ }));
    await fireEvent.click(await screen.findByRole("button", { name: /^Use artwork 640x360/ }));

    await waitFor(() => expect(toastMessages()).toContain("No room left"));
    expect(
      calls.some((call) => call.url.startsWith("/api/collections/12/art/background/match")),
    ).toBe(true);
  });

  it("saves one choice at a time", async () => {
    const held = heldRoute();
    const { calls } = mockFetchRoutes({
      "/api/library/items/1/art/poster/sources": {
        sources: { tmdb: [artCandidate({ url: "https://image.test/a.jpg" })] },
      },
      "/api/library/items/1/art/poster": held.route,
    });
    renderWithQueryClient(ArtSlotPanel, { slot: itemSlot, item });
    const choice = await screen.findByRole("button", { name: /^Use artwork/ });
    void fireEvent.click(choice);
    void fireEvent.click(choice);
    await tick();

    // What is dropped meanwhile is refused where it lands.
    const dataTransfer = { ...files(image), dropEffect: "" };
    await fireEvent.dragOver(document.body, { dataTransfer });
    expect(dataTransfer.dropEffect).toBe("none");
    await fireEvent.drop(document.body, { dataTransfer });
    held.answer({ ...selection("job"), selection: { status: "enqueued" } });

    await waitFor(() => expect(choice).toBeEnabled());
    expect(calls.filter((call) => call.init.method === "PUT")).toHaveLength(1);
    expect(uploadArt).not.toHaveBeenCalled();
  });

  it("keeps a season poster's choice for a show without a folder", async () => {
    mockFetchRoutes({
      "/api/library/items/1/art/season_poster/sources": {
        sources: { tmdb: [artCandidate({ url: "https://image.test/a.jpg" })] },
      },
      "/api/library/items/1/art/season_poster": selection(null),
    });
    renderWithQueryClient(ArtSlotPanel, {
      slot: { ...itemSlot, artType: "season_poster", seasonId: 3 },
      item,
    });
    await fireEvent.click(await screen.findByRole("button", { name: /^Use artwork/ }));

    await waitFor(() =>
      expect(toastMessages()).toContain(
        "Saved the season poster; the title has no folder to download it into.",
      ),
    );
  });

  it("takes one upload at a time, and says what is wrong with one", async () => {
    const uploading = Promise.withResolvers<never>();
    uploadArt.mockReturnValue(uploading.promise);
    mockFetchRoutes({
      "/api/tmdb/movie/348/art/poster/sources": { sources: {} },
      "/api/tmdb/movie/348/art/poster": () =>
        Response.json({ detail: "TMDB no longer lists it" }, { status: 404 }),
    });
    renderWithQueryClient(ArtSlotPanel, { slot: tmdbSlot, item: null });
    renderWithQueryClient(UploadArtButton);
    await screen.findByRole("button", { name: "Upload image as poster" });

    const large = new File([], "large.jpg", { type: "image/jpeg" });
    Object.defineProperty(large, "size", { value: MAX_IMAGE_BYTES + 1 });
    await upload(large);
    expect(toastMessages()).toContain(`Images may be at most ${MAX_IMAGE_BYTES / 1024 / 1024} MB`);

    void upload(image);
    void upload(image);
    await waitFor(() => expect(uploadArt).toHaveBeenCalledOnce());
    uploading.reject(new Error("Not an image"));
    await waitFor(() => expect(toastMessages()).toContain("Not an image"));

    await fireEvent.paste(document.body, {
      clipboardData: { files: [], getData: () => "https://image.test/a.jpg" },
    });
    await waitFor(() => expect(toastMessages()).toContain("TMDB no longer lists it"));
  });

  it("leaves alone what carries no image", async () => {
    const { calls } = mockFetchRoutes({
      "/api/tmdb/movie/348/art/poster/sources": { sources: {} },
    });
    renderWithQueryClient(ArtSlotPanel, { slot: tmdbSlot, item: null });
    await screen.findByText("No art sources found.");
    const asked = calls.length;
    // Text goes where the browser puts it.
    expect(
      await fireEvent.paste(document.body, {
        clipboardData: { files: [], getData: () => "Alien" },
      }),
    ).toBe(true);
    expect(await fireEvent.paste(document.body)).toBe(true);
    expect(await fireEvent.dragOver(document.body)).toBe(true);
    const selected = { types: ["text/plain"], files: [] };
    expect(await fireEvent.dragOver(document.body, { dataTransfer: selected })).toBe(true);

    const text = new File(["text"], "notes.txt", { type: "text/plain" });
    await fireEvent.drop(document.body, { dataTransfer: files(text) });
    expect(toastMessages()).toContain("Drop a JPEG or PNG image, or a link to one");
    expect(calls).toHaveLength(asked);
  });

  it("takes a typed link back, and offers to ask for art again", async () => {
    const outage = mockOutage({ "/api/tmdb/movie/348/art/poster/sources": { sources: {} } });
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: undefined });
    renderWithQueryClient(ArtSlotPanel, { slot: tmdbSlot, item: null });
    await screen.findByRole("button", { name: "Retry art sources" });
    outage.restore();
    await retryEach("art sources");
    expect(await screen.findByText("No art sources found.")).toBeInTheDocument();

    renderWithQueryClient(PasteArtButton);
    await fireEvent.click(screen.getByRole("button", { name: "Paste URL & save as poster" }));
    expect(await screen.findByLabelText("Image URL")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Cancel URL entry" }));
    expect(screen.queryByLabelText("Image URL")).toBeNull();
  });

  it("shows Mediux's art in its Sets for what Overture holds, and as images otherwise", async () => {
    const art = (number: number, in_set: boolean) =>
      artCandidate({
        source: "mediux",
        creator: "maker",
        url: `https://images.test/${number}.jpg`,
        in_set,
      });
    const sources = { mediux: [art(1, true), art(2, false)] };
    mockFetchRoutes({
      "/api/library/items/1/art/poster/sources": { sources },
      "/api/library/items/1/art-sets": { sets: [setSummary] },
      "/api/collections/12/art/background/sources": { sources: {} },
      "/api/collections/12/art-sets": { sets: [setSummary] },
      "/api/tmdb/movie/348/art/poster/sources": { sources },
    });
    const images = () => screen.queryAllByRole("button", { name: /^Use artwork .* by maker$/ });
    const sets = async () => screen.findByRole("region", { name: "Alien Set" });
    const unsaved = renderWithQueryClient(ArtSlotPanel, { slot: tmdbSlot, item: null });
    expect(await screen.findByRole("heading", { name: "MEDIUX" })).toBeInTheDocument();
    expect(images()).toHaveLength(2);
    unsaved.unmount();

    const panel = renderWithQueryClient(ArtSlotPanel, { slot: itemSlot, item });
    expect(await sets()).toBeInTheDocument();
    // What no Set holds is still offered.
    expect(await screen.findByRole("heading", { name: "Mediux, in no Set" })).toBeInTheDocument();
    expect(images()).toHaveLength(1);
    panel.unmount();

    const collection = renderWithQueryClient(ArtSlotPanel, { slot: collectionSlot, item: null });
    expect(await sets()).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Mediux, in no Set" })).toBeNull();
    collection.unmount();

    settingsState.load(appSettings({ auto_match_art: false, mediux_art: false }));
    renderWithQueryClient(ArtSlotPanel, { slot: itemSlot, item });
    expect(screen.queryByRole("heading", { name: "Mediux Sets" })).toBeNull();
  });

  it("lists TMDB, media servers, Mediux, OvertureDB and generated art, in that order", async () => {
    const art = (name: string) => [artCandidate({ url: `https://images.test/${name}.jpg` })];
    mockFetchRoutes({
      "/api/library/items/1/art/poster/sources": {
        sources: {
          generated: art("generated"),
          overturedb: art("overturedb"),
          Plex: art("plex"),
          mediux: art("mediux"),
          tmdb: art("tmdb"),
        },
        media_servers_left_out: true,
      },
      "/api/library/items/1/art-sets": { sets: [setSummary] },
    });
    renderWithQueryClient(ArtSlotPanel, { slot: itemSlot, item });
    await screen.findByRole("region", { name: "Alien Set" });
    await screen.findByRole("heading", { name: "TMDB" });
    expect(
      screen
        .getAllByRole("heading", { level: 3 })
        .map((heading) => heading.textContent.trim())
        .filter((name) => name !== "Alien Set"),
    ).toEqual(["TMDB", "PLEX", "Mediux Sets", "Mediux, in no Set", "OVERTUREDB", "GENERATED"]);
  });

  it("saves an image of a Set in the open slot as any other choice", async () => {
    observeNear({ atOnce: true });
    const slot = { season_id: null, tmdb_id: null };
    const poster: ArtSetSlot = { ...slot, art_type: "poster", item_id: 1, collection_id: null };
    const background: ArtSetSlot = {
      ...slot,
      art_type: "background",
      item_id: null,
      collection_id: 12,
    };
    const contents = (filled: ArtSetSlot) => ({
      ...setSummary,
      absent: 0,
      pieces: [
        {
          target: "Alien",
          slot: filled,
          art: artCandidate({ source: "mediux", creator: "maker", in_set: true }),
          selected: false,
          in_library: true,
        },
      ],
    });
    const { calls } = mockFetchRoutes({
      "/api/library/items/1/art/poster/sources": { sources: { mediux: [] } },
      "/api/library/items/1/art-sets": { sets: [setSummary] },
      "/api/library/items/1/art-sets/collection/5": contents(poster),
      "/api/library/items/1/art/poster": selection(null),
      "/api/collections/12/art/background/sources": { sources: { mediux: [] } },
      "/api/collections/12/art-sets": { sets: [setSummary] },
      "/api/collections/12/art-sets/5": contents(background),
      "/api/collections/12/art/background": { status: "ok" },
    });
    const saved = (path: string) =>
      calls.some(({ url, init }) => url === path && init.method !== "GET");
    const panel = renderWithQueryClient(ArtSlotPanel, { slot: itemSlot, item });
    await fireEvent.click(await screen.findByRole("button", { name: "Use Alien poster" }));
    await waitFor(() => expect(saved("/api/library/items/1/art/poster")).toBe(true));
    panel.unmount();

    renderWithQueryClient(ArtSlotPanel, { slot: collectionSlot, item: null });
    await fireEvent.click(await screen.findByRole("button", { name: "Use Alien background" }));
    await waitFor(() => expect(saved("/api/collections/12/art/background")).toBe(true));
    vi.unstubAllGlobals();
  });
});
