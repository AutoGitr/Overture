import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ArtCandidate,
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
import { observeNear, reportWidth } from "../../../helpers/observers";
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

const image = async (name: string) =>
  screen.findByRole("button", { name: new RegExp(`^(Use )?${name}$`) });
const images = () =>
  screen.getAllByRole("button", { name: /poster$|background$/ }).map((button) => button.title);
const toggleAll = async (action: "Select" | "Deselect") =>
  fireEvent.click(
    await screen.findByRole("checkbox", { name: `${action} all images of Dark Set` }),
  );

/** The background's slot, which none of the Sets below fill unless they say so. */
const save = vi.fn<(art: ArtCandidate) => Promise<boolean>>();
const open = { slot: piece({ slot: { art_type: "background" } }).slot, save };
const apply = async () => screen.findByRole("button", { name: "Apply" });

describe("ArtSets", () => {
  beforeEach(() => {
    queryClient.clear();
    save.mockReset();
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
    const { container } = renderWithQueryClient(ArtSets, { owner: item, open });

    const first = within(await screen.findByRole("region", { name: "Dark Set" }));
    expect(first.getByRole("link", { name: "Dark Set" })).toHaveAttribute(
      "href",
      "https://mediux.io/sets/5",
    );
    expect(await first.findByRole("button", { name: "S01 season poster" })).toBeDisabled();
    expect(first.getByText("In use")).toBeInTheDocument();
    expect(
      first.getByText("by maker | en | 1,200 downloads | 2 more not in your library"),
    ).toBeVisible();
    // A Set with nothing to show takes no room.
    await waitFor(() => expect(screen.queryByRole("region", { name: "Plain Set" })).toBeNull());
    expect(screen.getByText(/^1 more Set with nothing to show/)).toBeInTheDocument();

    const pictures = container.querySelectorAll("img");
    await fireEvent.error(pictures[2]!);
    expect(first.getByText("No preview")).toBeInTheDocument();
    expect(screen.getByText(/one creator's matching art/)).toBeInTheDocument();
  });

  it("applies the images chosen, and then shows them in use", async () => {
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
    renderWithQueryClient(ArtSets, { owner: item, open });
    // All of a Set is applied unless told otherwise.
    const background = await image("Dark background");
    expect(background).toHaveAttribute("aria-pressed", "true");
    await toggleAll("Deselect");
    expect(background).toHaveAttribute("aria-pressed", "false");
    expect(await apply()).toBeDisabled();
    await toggleAll("Select");
    await fireEvent.click(background);
    expect(background).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("checkbox", { name: /^Select all images/ })).toBePartiallyChecked();
    await fireEvent.click(background);
    await fireEvent.click(background);
    await fireEvent.click(await apply());

    await waitFor(() => expect(toastMessages()).toContain("Applied 1 image by maker."));
    await waitFor(async () => expect(await image("Dark poster")).toHaveTextContent("In use"));
    const sent = calls.find((call) => call.init.method === "POST");
    expect(sent?.init.body).toBe(JSON.stringify({ slots: [piece().slot] }));
  });

  it("offers no choice where a Set has one image to apply", async () => {
    const { calls } = mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: ({ init }: FetchCall) =>
        Response.json(init.method === "POST" ? { applied: 1, errors: [] } : contents([piece()])),
    });
    renderWithQueryClient(ArtSets, { owner: item, open });
    const only = await screen.findByRole("button", { name: "Use Dark poster" });
    expect(screen.queryByRole("checkbox", { name: /images of Dark Set$/ })).toBeNull();
    expect(await apply()).toBeEnabled();
    await fireEvent.click(only);
    await waitFor(() => expect(calls.some(({ init }) => init.method === "POST")).toBe(true));
  });

  it("saves the open slot's image alone as any other choice there", async () => {
    const { calls } = mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece(), piece({ slot: { art_type: "background" } })]),
    });
    renderWithQueryClient(ArtSets, { owner: item, open });
    await fireEvent.click(await image("Dark poster"));
    save.mockResolvedValueOnce(true);
    await fireEvent.click(await apply());
    await waitFor(async () => expect(await apply()).toBeEnabled());
    expect(save).toHaveBeenLastCalledWith(piece().art);
    expect(calls.every(({ init }) => init.method === "GET")).toBe(true);
  });

  it("lays Sets out anew as the width changes", async () => {
    mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents(
        Array.from({ length: 9 }, (_, season_id) => piece({ slot: { season_id } })),
      ),
    });
    renderWithQueryClient(ArtSets, { owner: item, open });
    const region = await screen.findByRole("region", { name: "Dark Set" });
    await waitFor(() => expect(region.style.width).toBe("1000px"));
    reportWidth(region.parentElement!, 340);
    await waitFor(() => expect(region.style.width).toBe("340px"));
  });

  it("shows nothing where Mediux has no Sets", async () => {
    const { calls } = mockFetchRoutes({ [SETS]: { sets: [] } });
    renderWithQueryClient(ArtSets, { owner: item, open });
    expect(screen.getByRole("heading", { name: "Mediux Sets" })).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Mediux Sets" })).toBeNull());
    expect(calls).toHaveLength(1);
  });

  it("shows only the kinds of art ticked, and remembers them", async () => {
    mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece(), piece({ slot: { art_type: "background" } })]),
    });
    const popup = renderWithQueryClient(ArtSets, { owner: item, open });
    await image("Dark background");
    expect(screen.getByRole("checkbox", { name: "Season posters" })).toBeChecked();
    await fireEvent.click(screen.getByRole("checkbox", { name: "Backgrounds" }));
    expect(screen.queryByRole("button", { name: "Dark background" })).toBeNull();
    expect(images()).toEqual(["Dark poster"]);

    popup.unmount();
    renderWithQueryClient(ArtSets, { owner: item, open });
    expect(await screen.findByRole("checkbox", { name: "Backgrounds" })).not.toBeChecked();
  });

  it("covers a movie's whole franchise, the movie's own art first", async () => {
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
    renderWithQueryClient(ArtSets, { owner: item, open });
    await image("Saga poster");
    // Storing a movie takes its details from TMDB, which is not set up.
    expect(screen.queryByRole("checkbox", { name: "Movies not in your library" })).toBeNull();
    expect(screen.getByText(/ 1 more not in your library$/)).toBeVisible();
    expect(screen.queryByRole("checkbox", { name: "Season posters" })).toBeNull();
    expect(images()).toEqual(["Part 1 poster", "Saga poster", "Part 2 poster"]);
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
    renderWithQueryClient(ArtSets, { owner: item, open });
    await image("Part 1 poster");
    expect(images()).toHaveLength(1);
    expect(screen.getByText(/ 2 more not in your library$/)).toBeVisible();

    await fireEvent.click(screen.getByRole("checkbox", { name: "Movies not in your library" }));
    expect(await image("Part 2 poster")).toBeInTheDocument();
    expect(screen.getByText("Not in library")).toBeInTheDocument();
    expect(screen.getByText(/ 1 more not in your library$/)).toBeVisible();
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
      open,
    });
    const button = await apply();

    await fireEvent.click(button);
    await waitFor(() =>
      expect(toastMessages()).toContain("Applied 1 image by maker. Dark: No room left"),
    );
    await waitFor(() => expect(button).toHaveAttribute("aria-busy", "false"));
    await fireEvent.click(button);
    await waitFor(() => expect(toastMessages()).toContain("Mediux is paused"));
    // What was chosen stays chosen, to try again.
    await waitFor(() => expect(button).toBeEnabled());
  });

  it("reads a Set once it nears the view", async () => {
    const watching = observeNear({ atOnce: false });
    const { calls } = mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece()]),
    });
    renderWithQueryClient(ArtSets, { owner: item, open });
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
    renderWithQueryClient(ArtSets, { owner: item, open });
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
    renderWithQueryClient(ArtSets, { owner: item, open });
    const retry = await screen.findByRole("button", { name: "Retry Dark Set" });
    expect(screen.queryByText("Loading images...")).toBeNull();
    down = false;
    await fireEvent.click(retry);
    expect(await image("Dark poster")).toBeInTheDocument();
  });
});
