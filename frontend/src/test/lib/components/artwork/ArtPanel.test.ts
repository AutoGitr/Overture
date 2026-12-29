import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { tick, type ComponentProps } from "svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ArtPanel from "../../../../lib/components/artwork/ArtPanel.svelte";
import PasteArtButton from "../../../../lib/components/artwork/PasteArtButton.svelte";
import UploadArtButton from "../../../../lib/components/artwork/UploadArtButton.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { downloadState } from "../../../../lib/stores/downloadState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { heldRoute, mockFetchRoutes, sent } from "../../../helpers/fetch";
import {
  appSettings,
  artCandidate,
  artMatchResponse,
  itemSubject,
  mediaItem,
  season,
  tmdbPreview,
} from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

// jsdom's own File does not let fetch read its bytes.
const uploadArt = vi.hoisted(() => vi.fn());
vi.mock("../../../../generated/rest/sdk.gen", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../../generated/rest/sdk.gen")>()),
  uploadArt,
}));

const POSTER = "/api/library/items/1/art/poster";
const SEASON_POSTER = "/api/library/items/1/art/season_poster";
const LINK = "https://images.test/poster.jpg";

/** What saving a choice answers, with the title as the server then stores it. */
function selection(jobId: string | null, item = mediaItem({ id: 1, title: "Saved" })) {
  return { selection: { job_id: jobId, status: jobId ? "enqueued" : "selected" }, item };
}

/** The art panel with the header's buttons, as DetailPanel shows them, answering *routes*. */
function open(
  routes: Record<string, unknown>,
  props: Partial<ComponentProps<typeof ArtPanel>> = {},
) {
  const api = mockFetchRoutes({
    [`${POSTER}/sources`]: { sources: {} },
    [`${SEASON_POSTER}/sources`]: { sources: {} },
    [`${POSTER}/match`]: artMatchResponse(),
    [POSTER]: selection("art-job"),
    ...routes,
  });
  const shown: ComponentProps<typeof ArtPanel> = {
    subject: itemSubject(mediaItem({ id: 1 })),
    view: "poster",
    onopen: vi.fn(),
    ...props,
  };
  const view = renderWithQueryClient(ArtPanel, shown);
  renderWithQueryClient(PasteArtButton);
  renderWithQueryClient(UploadArtButton);
  return { ...api, ...view, props: shown };
}

function stubClipboard(readText?: () => Promise<string>) {
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: readText ? { readText } : undefined,
  });
}

/** Ctrl+V outside any input on the art tab. */
async function paste(url: string, files: File[] = []) {
  await fireEvent.paste(document.body, { clipboardData: { files, getData: () => url } });
}

/** Clipboard unreadable (e.g. plain HTTP): the button opens a URL field instead. */
async function enterUrl(url: string) {
  await fireEvent.click(screen.getByRole("button", { name: /Paste URL/ }));
  const input = await screen.findByLabelText("Image URL");
  await fireEvent.input(input, { target: { value: url } });
  await fireEvent.click(screen.getByRole("button", { name: "Save" }));
  return input;
}

const saves = (calls: { init: RequestInit }[]) =>
  calls.filter((call) => call.init.method === "PUT").length;

describe("ArtPanel", () => {
  beforeEach(async () => {
    queryClient.clear();
    uploadArt.mockReset();
    downloadState.replaceSnapshot([]);
    settingsState.load(appSettings({ auto_match_art: false }));
    await navigate("/movies/1-test/art/poster" as "/movies");
    stubClipboard();
  });

  it("shows all source candidates with lazy images and highlights local matches", async () => {
    settingsState.load(appSettings({ auto_match_art: true }));
    const art = (name: string | number) =>
      artCandidate({ url: `https://image.tmdb.org/t/p/original/${name}.jpg` });
    const view = open({
      [`${POSTER}/sources`]: { sources: { tmdb: Array.from({ length: 7 }, (_, n) => art(n)) } },
      [`${POSTER}/match`]: artMatchResponse({ matches: [art("matched")] }),
    });
    await waitFor(() =>
      expect(view.getAllByRole("button", { name: /^Use artwork/ })).toHaveLength(8),
    );
    expect(screen.getByRole("heading", { name: "TMDB" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "MATCHED" })).toBeInTheDocument();
    expect(screen.getByText("7")).toHaveAttribute("data-tone", "muted");
    expect(screen.getByText("1", { selector: "span.badge" })).toHaveAttribute(
      "data-tone",
      "success",
    );
    const cards = view.getAllByRole("button", { name: /^Use artwork/ });
    for (const card of cards) expect(card.querySelector("img")).toHaveAttribute("loading", "lazy");
  });

  it("loads the media servers' art the settings leave out, keeping TMDB's shown", async () => {
    const tmdb = [artCandidate({ url: "https://image.tmdb.org/t/p/original/a.jpg" })];
    const Plex = [artCandidate({ url: "https://plex.test/b.jpg" })];
    open({
      [`${POSTER}/sources`]: ({ url }: { url: string }) =>
        Response.json(
          url.includes("media_servers=true")
            ? { sources: { tmdb, Plex }, media_servers_left_out: false }
            : { sources: { tmdb }, media_servers_left_out: true },
        ),
    });

    await fireEvent.click(await screen.findByRole("button", { name: "Load from media servers" }));

    expect(await screen.findByRole("heading", { name: "PLEX" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /^Use artwork/ })).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Load from media servers" })).toBeNull();
  });

  it("advances only after a successful artwork selection", async () => {
    settingsState.load(appSettings({ auto_match_art: false, auto_advance: "slots_and_items" }));
    open({});
    await paste(LINK);
    await expect.poll(() => route.pathname).toBe("/movies/1-saved/art/background");
  });

  it("matches the selected slot independently of a previous pending match", async () => {
    settingsState.load(appSettings({ auto_match_art: true }));
    const [first, second] = [heldRoute(), heldRoute()];
    const { rerender, props, calls } = open({
      [`${POSTER}/match`]: first.route,
      "/api/library/items/2/art/poster/sources": { sources: {} },
      "/api/library/items/2/art/poster/match": second.route,
    });
    const asked = (id: number) =>
      calls.some((call) => call.url.startsWith(`/api/library/items/${id}/art/poster/match`));
    await waitFor(() => expect(asked(1)).toBe(true));

    await rerender({ ...props, subject: itemSubject(mediaItem({ id: 2 })) });
    await waitFor(() => expect(asked(2)).toBe(true));
    second.answer(artMatchResponse());
    expect(await screen.findByText(/No match - nothing within distance/)).toBeInTheDocument();

    first.answer(artMatchResponse({ matches: [artCandidate({ url: LINK, source: "tmdb" })] }));
    await first.route();
    await tick();
    expect(screen.queryByText("MATCHED")).not.toBeInTheDocument();
    expect(screen.getByText(/No match - nothing within distance/)).toBeInTheDocument();
  });

  it("keeps a queued download attached to the season that requested it", async () => {
    const held = heldRoute();
    const { rerender, props, calls } = open(
      {
        "/api/library/items/1/seasons": [
          season({ id: 11, media_item_id: 1, season_num: 1, title: "Season One" }),
          season({ id: 12, media_item_id: 1, season_num: 2, title: "Season Two" }),
        ],
        [SEASON_POSTER]: held.route,
      },
      { subject: itemSubject(mediaItem({ id: 1, media_type: "show" })), view: "season:1" },
    );
    await screen.findByRole("button", { name: "Paste URL & save as season poster" });
    await paste("https://images.test/one.jpg");
    await waitFor(() => expect(saves(calls)).toBe(1));

    await rerender({ ...props, view: "season:2" });
    await screen.findByText("Season Two");
    await fireEvent.click(screen.getByRole("button", { name: /Paste URL/ }));
    const input = await screen.findByLabelText("Image URL");
    await fireEvent.input(input, { target: { value: "https://images.test/two.jpg" } });
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();

    held.answer(selection("download-1"));
    await waitFor(() =>
      expect(downloadState.getJobsForItem(1)).toMatchObject([
        { job_id: "download-1", asset: "season_poster", season_id: 11 },
      ]),
    );
    expect(screen.getByLabelText("Image URL")).toHaveValue("https://images.test/two.jpg");
  });

  it("saves the clipboard URL in one click when the clipboard is readable", async () => {
    // The backend canonicalises the link; the panel only trims it.
    stubClipboard(async () => " https://theposterdb.com/poster/207889 ");
    const { calls } = open({});
    await fireEvent.click(screen.getByRole("button", { name: "Paste URL & save as poster" }));
    await waitFor(() =>
      expect(sent(calls, "PUT")).toEqual({ url: "https://theposterdb.com/poster/207889" }),
    );
    expect(screen.queryByLabelText("Image URL")).not.toBeInTheDocument();
  });

  it.each([
    [
      "chosen",
      async (file: File) => {
        await fireEvent.click(screen.getByRole("button", { name: "Upload image as poster" }));
        await fireEvent.change(document.querySelector("input[type=file]")!, {
          target: { files: [file] },
        });
      },
    ],
    ["pasted", async (file: File) => paste("", [file])],
    [
      "dropped",
      async (file: File) => {
        const dataTransfer = { types: ["Files"], files: [file], getData: () => "" };
        expect(await fireEvent.dragOver(document.body, { dataTransfer })).toBe(false);
        await fireEvent.drop(document.body, { dataTransfer });
      },
    ],
  ])("uploads an image file %s on the art tab, and saves it into the slot", async (_how, give) => {
    const uploaded = { upload_hash: "b".repeat(64), width: 1000, height: 1500 };
    uploadArt.mockResolvedValue(uploaded);
    const { calls } = open({});
    const file = new File(["png"], "poster.png", { type: "image/png" });

    await give(file);

    await waitFor(() => expect(sent(calls, POSTER)).toEqual(uploaded));
    expect(uploadArt).toHaveBeenCalledWith(expect.objectContaining({ body: file }));
  });

  it("saves the first link of an image dragged in from another page", async () => {
    const { calls } = open({});
    const links =
      "# from a page\r\nhttps://images.test/dragged.jpg\r\nhttps://images.test/other.jpg";
    await fireEvent.drop(document.body, {
      dataTransfer: {
        types: ["text/uri-list", "text/plain"],
        files: [],
        getData: (type: string) => (type === "text/uri-list" ? links : ""),
      },
    });
    await waitFor(() =>
      expect(sent(calls, "PUT")).toEqual({ url: "https://images.test/dragged.jpg" }),
    );
  });

  it("saves nothing for a drag within the page, a paste into a field or text that is no link", async () => {
    stubClipboard(async () => "Alien (1979)");
    const { calls } = open({});
    const dataTransfer = { types: ["text/uri-list"], files: [], getData: () => LINK };
    await fireEvent.dragStart(document.body);
    expect(await fireEvent.dragOver(document.body, { dataTransfer })).toBe(true);
    await fireEvent.drop(document.body, { dataTransfer });
    await fireEvent.dragEnd(document.body);

    await fireEvent.paste(screen.getByRole("spinbutton"), {
      clipboardData: { files: [], getData: () => LINK },
    });

    await fireEvent.click(screen.getByRole("button", { name: /Paste URL/ }));
    expect(await screen.findByText("That is not an image URL")).toBeInTheDocument();
    expect(saves(calls)).toBe(0);
  });

  it("shows the chosen candidate on the detail page only once the server accepts it", async () => {
    const preview_url = "https://images.test/preview.jpg";
    const held = heldRoute();
    const { calls } = open({
      [`${POSTER}/sources`]: { sources: { tmdb: [artCandidate({ url: LINK, preview_url })] } },
      [POSTER]: held.route,
    });
    await fireEvent.click(await screen.findByRole("button", { name: /^Use artwork/ }));
    await waitFor(() =>
      expect(sent(calls, "PUT")).toEqual({ url: LINK, width: 1000, height: 1500 }),
    );
    expect(downloadState.previewFor(1, "poster")).toBeNull();

    held.answer(selection("art-job"));
    await waitFor(() => expect(downloadState.previewFor(1, "poster")).toBe(preview_url));
    expect(downloadState.getJobsForItem(1)).toMatchObject([
      { job_id: "art-job", asset: "poster", season_id: null },
    ]);
  });

  it("keeps a refused link for another try, and previews no link", async () => {
    let refused = true;
    const { calls } = open({
      [POSTER]: () =>
        refused
          ? Response.json({ detail: "Cannot queue image" }, { status: 400 })
          : Response.json(selection("art-job")),
    });
    const input = await enterUrl(LINK);
    expect(await screen.findByText("Cannot queue image")).toBeInTheDocument();
    expect(input).toHaveValue(LINK);
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeEnabled();

    refused = false;
    await fireEvent.click(save);
    await waitFor(() => expect(downloadState.getJobsForItem(1)).toHaveLength(1));
    expect(saves(calls)).toBe(2);
    expect(downloadState.previewFor(1, "poster")).toBeNull();
  });

  it("matches within the distance entered, which is at most 10", async () => {
    const { calls } = open({});
    expect((await screen.findByText(/Distance/)).textContent).toContain("≤");
    const threshold = screen.getByLabelText(/Distance/);
    expect(threshold).toHaveValue(3);
    await fireEvent.input(threshold, { target: { value: "15" } });
    await fireEvent.change(threshold);
    expect(threshold).toHaveValue(10);

    await fireEvent.click(screen.getByRole("button", { name: "Match poster" }));
    await waitFor(() =>
      expect(calls.some((call) => call.url === `${POSTER}/match?threshold=10`)).toBe(true),
    );
  });

  it("says why a match failed, and offers another", async () => {
    open({
      [`${POSTER}/match`]: () => Response.json({ detail: "server unavailable" }, { status: 400 }),
    });
    const match = await screen.findByRole("button", { name: "Match poster" });
    await fireEvent.click(match);
    expect(await screen.findByText("Error - server unavailable")).toBeInTheDocument();
    expect(match).toBeEnabled();
  });

  it("uploads nothing when the file choice is cancelled", async () => {
    const { calls } = open({});
    await screen.findByRole("button", { name: "Upload image as poster" });
    await fireEvent.change(document.querySelector("input[type=file]")!, { target: { files: [] } });
    expect(uploadArt).not.toHaveBeenCalled();
    expect(saves(calls)).toBe(0);
  });
});

describe("ArtPanel for TMDB titles", () => {
  const TMDB = "/api/tmdb/show/1399/art";
  const preview = tmdbPreview({
    media_type: "show" as const,
    tmdb_id: 1399,
    title: "Show",
    year: 2011,
    seasons: [{ season_num: 1, title: "Season 1", poster_url: null, poster_preview_url: null }],
  });
  const sources = { sources: { tmdb: [artCandidate({ url: "https://images.test/tmdb.jpg" })] } };

  beforeEach(async () => {
    queryClient.clear();
    downloadState.replaceSnapshot([]);
    settingsState.load(appSettings({ auto_match_art: true }));
    await navigate("/shows/tmdb-1399-show/art/poster" as "/shows");
    stubClipboard();
  });

  it("lists sources by TMDB ID and never matches", async () => {
    const { calls } = open(
      { [`${TMDB}/poster/sources`]: sources },
      { subject: { kind: "tmdb", preview } },
    );
    expect(await screen.findByText("TMDB")).toBeInTheDocument();
    expect(calls.map((call) => call.url)).toEqual([`${TMDB}/poster/sources`]);
    expect(screen.queryByRole("button", { name: /Match poster/ })).not.toBeInTheDocument();
  });

  it("stores the title with its first season poster and opens the stored item", async () => {
    const { calls } = open(
      {
        [`${TMDB}/season_poster/sources`]: sources,
        [`${TMDB}/season_poster`]: selection(null, mediaItem({ id: 7, media_type: "show" })),
      },
      { subject: { kind: "tmdb", preview }, view: "season:1" },
    );
    await screen.findByText("Season 1");
    await paste("https://images.test/one.jpg");

    await expect.poll(() => route.pathname).toMatch(/^\/shows\/7-.*\/art\/seasons\/1$/);
    expect(calls.some((call) => call.url === `${TMDB}/season_poster?season_num=1`)).toBe(true);
    expect(downloadState.activeCount).toBe(0);
  });

  it("resets a slot when a movie and show share a TMDB ID", async () => {
    const { rerender, props, calls } = open({}, { subject: { kind: "tmdb", preview } });
    await fireEvent.click(screen.getByRole("button", { name: /Paste URL/ }));
    expect(await screen.findByLabelText("Image URL")).toBeInTheDocument();

    const movie = { ...preview, media_type: "movie" as const, title: "Different movie" };
    await rerender({ ...props, subject: { kind: "tmdb", preview: movie } });

    await waitFor(() => expect(screen.queryByLabelText("Image URL")).not.toBeInTheDocument());
    expect(calls.some((call) => call.url === "/api/tmdb/movie/1399/art/poster/sources")).toBe(true);
  });
});
