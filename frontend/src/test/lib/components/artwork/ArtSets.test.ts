import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ArtSetPiece,
  ArtSetResponse,
  ArtSetSlot,
  ArtSetSummary,
} from "../../../../generated/rest/types.gen";
import ArtSets from "../../../../lib/components/artwork/ArtSets.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes, mockOutage, type FetchCall } from "../../../helpers/fetch";
import { appSettings, artCandidate } from "../../../helpers/fixtures";
import { toastMessages } from "../../../helpers/notifications";
import { renderWithQueryClient, retryEach } from "../../../helpers/render";

const SETS = "/api/library/items/1/art-sets";
const item = { kind: "item", id: 1 } as const;

function summary(overrides: Partial<ArtSetSummary> = {}): ArtSetSummary {
  return {
    kind: "show",
    set_id: 5,
    title: "Dark Set",
    creator: "maker",
    language: "en",
    downloads: 1200,
    ...overrides,
  };
}

function piece({
  slot,
  ...overrides
}: Partial<Omit<ArtSetPiece, "slot">> & { slot?: Partial<ArtSetSlot> } = {}): ArtSetPiece {
  return {
    target: "Dark",
    slot: {
      art_type: "poster",
      item_id: 1,
      season_id: null,
      collection_id: null,
      tmdb_id: null,
      ...slot,
    },
    art: artCandidate({ source: "mediux", creator: "maker" }),
    selected: false,
    in_library: true,
    ...overrides,
  };
}

const contents = (pieces: ArtSetPiece[], of = summary(), absent = 0): ArtSetResponse => ({
  ...of,
  pieces,
  absent,
});

const image = async (name: string) => screen.findByRole("button", { name });
const apply = async (count: string) => screen.findByRole("button", { name: `Apply ${count}` });

/** The observers of Sets still out of view. */
let watching: { near: (isIntersecting: boolean) => void }[];

/** Reports each element as it is watched, or once a test says so. */
function observeNear({ atOnce }: { atOnce: boolean }) {
  watching = [];
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      readonly near: (isIntersecting: boolean) => void;
      constructor(report: (entries: { isIntersecting: boolean }[]) => void) {
        this.near = (isIntersecting) => report([{ isIntersecting }]);
      }
      observe() {
        if (atOnce) this.near(true);
        else watching.push(this);
      }
      disconnect() {}
    },
  );
}

describe("ArtSets", () => {
  beforeEach(() => {
    queryClient.clear();
    localStorage.clear();
    settingsState.load(appSettings({ tmdb_configured: false }));
    observeNear({ atOnce: true });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("shows every Set in full, the most downloaded first", async () => {
    const other = summary({ set_id: 6, title: "Plain Set", creator: "second", language: null });
    mockFetchRoutes({
      [SETS]: { sets: [summary(), other] },
      [`${SETS}/show/5`]: contents(
        [
          piece(),
          piece({
            slot: { art_type: "season_poster", season_id: 3 },
            target: "S01",
            selected: true,
          }),
          piece({
            slot: { art_type: "background" },
            art: artCandidate({ width: null, height: null, preview_url: null }),
          }),
        ],
        summary(),
        2,
      ),
      [`${SETS}/show/6`]: contents([], other),
    });
    const { container } = renderWithQueryClient(ArtSets, { owner: item });

    const first = within(await screen.findByRole("region", { name: "Dark Set" }));
    expect(first.getByRole("link", { name: "Dark Set" })).toHaveAttribute(
      "href",
      "https://mediux.io/sets/5",
    );
    expect(first.getByText("by maker | en | 1,200 downloads")).toBeInTheDocument();
    expect(await first.findByRole("button", { name: "S01 season poster Selected" })).toBeDisabled();
    expect(first.getByText("2 more images for what your library does not have.")).toBeVisible();
    const second = within(screen.getByRole("region", { name: "Plain Set" }));
    expect(second.getByText("by second | 1,200 downloads")).toBeInTheDocument();
    expect(await second.findByText(/Nothing to show/)).toBeInTheDocument();
    expect(second.queryByRole("button")).toBeNull();

    const pictures = container.querySelectorAll("img");
    await fireEvent.error(pictures[2]!);
    expect(first.getByText("No preview")).toBeInTheDocument();
    expect(screen.getByText(/one creator's matching art/)).toBeInTheDocument();
  });

  it("applies the images not left out, and then shows them selected", async () => {
    let applied = false;
    const { calls } = mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: ({ init }: FetchCall) => {
        if (init.method === "POST") {
          applied = true;
          return Response.json({ applied: 1, errors: [] });
        }
        return Response.json(
          contents([piece({ selected: applied }), piece({ slot: { art_type: "background" } })]),
        );
      },
    });
    renderWithQueryClient(ArtSets, { owner: item });
    expect(await apply("2 images")).toBeEnabled();

    await fireEvent.click(screen.getByRole("button", { name: "Leave all out" }));
    expect(await apply("0 images")).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: "Choose all" }));
    const background = await image("Dark background");
    expect(background).toHaveAttribute("aria-pressed", "true");
    await fireEvent.click(background);
    expect(background).toHaveAttribute("aria-pressed", "false");
    await fireEvent.click(await apply("1 image"));

    expect(await image("Dark poster Selected")).toBeDisabled();
    expect(toastMessages()).toContain("Applied 1 image by maker.");
    const sent = calls.find((call) => call.init.method === "POST");
    expect(sent?.init.body).toBe(JSON.stringify({ slots: [piece().slot] }));
    await fireEvent.click(background);
    expect(await apply("1 image")).toBeEnabled();
  });

  it("shows only the kinds of art ticked, and remembers them", async () => {
    mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece(), piece({ slot: { art_type: "background" } })]),
    });
    const popup = renderWithQueryClient(ArtSets, { owner: item });
    await image("Dark background");
    expect(screen.getByRole("checkbox", { name: "Season posters" })).toBeChecked();
    expect(screen.queryByRole("checkbox", { name: "Only this title" })).toBeNull();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Backgrounds" }));
    expect(screen.queryByRole("button", { name: "Dark background" })).toBeNull();
    expect(await apply("1 image")).toBeEnabled();

    popup.unmount();
    renderWithQueryClient(ArtSets, { owner: item });
    expect(await screen.findByRole("checkbox", { name: "Backgrounds" })).not.toBeChecked();
  });

  it("covers a movie's whole franchise, or only the movie", async () => {
    const saga = summary({ kind: "collection", title: "Saga Set" });
    mockFetchRoutes({
      [SETS]: { sets: [saga] },
      [`${SETS}/collection/5`]: contents(
        [
          piece({ slot: { item_id: null, collection_id: 4 }, target: "Saga" }),
          piece({ target: "Part 1" }),
          piece({ slot: { item_id: 2 }, target: "Part 2" }),
        ],
        saga,
        1,
      ),
    });
    renderWithQueryClient(ArtSets, { owner: item });
    expect(await apply("3 images")).toBeEnabled();
    // Storing a movie takes its details from TMDB, which is not set up.
    expect(screen.queryByRole("checkbox", { name: "Movies not in your library" })).toBeNull();
    expect(screen.getByText("1 more image for what your library does not have.")).toBeVisible();
    expect(screen.queryByRole("checkbox", { name: "Season posters" })).toBeNull();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Only this title" }));
    expect(await apply("1 image")).toBeEnabled();
    expect(await image("Part 1 poster")).toBeInTheDocument();
    expect(screen.queryByText(/more image/)).toBeNull();
  });

  it("offers a franchise's movies outside the library once asked to", async () => {
    settingsState.load(appSettings({ tmdb_configured: true }));
    const saga = summary({ kind: "collection", title: "Saga Set" });
    mockFetchRoutes({
      [SETS]: { sets: [saga] },
      [`${SETS}/collection/5`]: contents(
        [
          piece({ target: "Part 1" }),
          piece({ slot: { item_id: null, tmdb_id: 2 }, target: "Part 2", in_library: false }),
        ],
        saga,
        1,
      ),
    });
    renderWithQueryClient(ArtSets, { owner: item });
    expect(await apply("1 image")).toBeEnabled();
    expect(screen.getByText("2 more images for what your library does not have.")).toBeVisible();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Movies not in your library" }));
    expect(await apply("2 images")).toBeEnabled();
    expect(await image("Part 2 poster Not in library")).toBeInTheDocument();
    expect(screen.getByText("1 more image for what your library does not have.")).toBeVisible();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Only this title" }));
    expect(await apply("1 image")).toBeEnabled();
    expect(screen.queryByRole("checkbox", { name: "Movies not in your library" })).toBeNull();
  });

  it("says which of a collection's images could not be saved, or why none were", async () => {
    let refused = false;
    const path = "/api/collections/12/art-sets";
    mockFetchRoutes({
      [path]: { sets: [summary({ kind: "collection" })] },
      [`${path}/5`]: ({ init }: FetchCall) => {
        if (init.method !== "POST") {
          return Response.json(contents([piece(), piece({ slot: { item_id: 2 } })]));
        }
        if (refused) return Response.json({ detail: "Mediux is paused" }, { status: 400 });
        refused = true;
        return Response.json({ applied: 1, errors: ["Dark: No room left"] });
      },
    });
    renderWithQueryClient(ArtSets, {
      owner: { kind: "collection", id: 12 },
    });
    const button = await apply("2 images");

    await fireEvent.click(button);
    await waitFor(() =>
      expect(toastMessages()).toContain("Applied 1 image by maker. Dark: No room left"),
    );
    await waitFor(() => expect(button).toBeEnabled());
    await fireEvent.click(button);
    await waitFor(() => expect(toastMessages()).toContain("Mediux is paused"));
  });

  it("reads a Set once it nears the view", async () => {
    observeNear({ atOnce: false });
    const { calls } = mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece()]),
    });
    renderWithQueryClient(ArtSets, { owner: item });
    expect(await screen.findByText("Loading images...")).toBeInTheDocument();
    watching[0]!.near(false);
    expect(calls).toHaveLength(1);
    watching[0]!.near(true);
    expect(await image("Dark poster")).toBeInTheDocument();
  });

  it("offers to ask again when Mediux does not answer", async () => {
    const outage = mockOutage({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece()]),
    });
    renderWithQueryClient(ArtSets, { owner: item });
    await screen.findByRole("button", { name: "Retry Sets" });
    outage.restore();
    await retryEach("Sets");
    expect(await image("Dark poster")).toBeInTheDocument();
  });

  it("offers to ask for a Set again", async () => {
    let down = true;
    mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: () =>
        down
          ? Response.json({ detail: "Mediux is paused" }, { status: 400 })
          : Response.json(contents([piece()])),
    });
    renderWithQueryClient(ArtSets, { owner: item });
    const retry = await screen.findByRole("button", { name: "Retry Dark Set" });
    expect(screen.queryByText("Loading images...")).toBeNull();
    down = false;
    await fireEvent.click(retry);
    expect(await image("Dark poster")).toBeInTheDocument();
  });
});
