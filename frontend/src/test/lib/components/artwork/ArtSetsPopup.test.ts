import { fireEvent, screen, waitFor, within } from "@testing-library/svelte";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ArtSetPiece,
  ArtSetResponse,
  ArtSetSummary,
} from "../../../../generated/rest/types.gen";
import ArtSetsPopup from "../../../../lib/components/artwork/ArtSetsPopup.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { mockFetchRoutes, mockOutage, type FetchCall } from "../../../helpers/fetch";
import { artCandidate } from "../../../helpers/fixtures";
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

function piece(overrides: Partial<ArtSetPiece> = {}): ArtSetPiece {
  return {
    target: "Dark",
    art_type: "poster",
    item_id: 1,
    season_id: null,
    art: artCandidate({ source: "mediux", creator: "maker" }),
    selected: false,
    ...overrides,
  };
}

const contents = (pieces: ArtSetPiece[], of = summary()): ArtSetResponse => ({ ...of, pieces });

describe("ArtSetsPopup", () => {
  beforeEach(() => {
    queryClient.clear();
  });

  it("shows the most downloaded Set first, and another once chosen", async () => {
    const other = summary({ set_id: 6, title: "Plain Set", creator: "second", language: null });
    mockFetchRoutes({
      [SETS]: { sets: [summary(), other] },
      [`${SETS}/show/5`]: contents([
        piece(),
        piece({ target: "Dark S01", art_type: "season_poster", season_id: 3, selected: true }),
        piece({
          art_type: "background",
          art: artCandidate({ width: null, height: null, preview_url: null }),
        }),
      ]),
      [`${SETS}/show/6`]: contents([], other),
    });
    const onclose = vi.fn();
    renderWithQueryClient(ArtSetsPopup, { owner: item, onclose });

    expect(await screen.findByRole("img", { name: "Dark S01 season poster" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Posters" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Backgrounds" })).toBeInTheDocument();
    expect(screen.getByText("Selects 2 images by maker.")).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "What does this do?" }));
    expect(screen.getByText(/one creator's matching art/)).toBeInTheDocument();
    const list = within(screen.getByRole("list", { name: "Sets" }));
    const first = list.getByRole("button", { name: /Dark Set/ });
    expect(first).toHaveTextContent("by maker | en | 1,200 downloads");
    expect(first).toHaveAttribute("aria-pressed", "true");
    await fireEvent.error(screen.getByRole("img", { name: "Dark background" }));
    expect(screen.getByText("No preview")).toBeInTheDocument();

    await fireEvent.click(list.getByRole("button", { name: /Plain Set/ }));
    expect(await screen.findByText(/Nothing in this Set fits/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Apply Set" })).toBeDisabled();
    await fireEvent.click(screen.getByRole("button", { name: "Close popup" }));
    expect(onclose).toHaveBeenCalledOnce();
  });

  it("applies a title's Set, and then has nothing left to select", async () => {
    let applied = false;
    const { calls } = mockFetchRoutes({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: ({ init }: FetchCall) => {
        if (init.method === "POST") {
          applied = true;
          return Response.json({ applied: 1, errors: [] });
        }
        return Response.json(contents([piece({ selected: applied })]));
      },
    });
    renderWithQueryClient(ArtSetsPopup, { owner: item, onclose: vi.fn() });
    expect(await screen.findByText("Selects 1 image by maker.")).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "Apply Set" }));

    expect(await screen.findByText("Every image is selected.")).toBeInTheDocument();
    expect(toastMessages()).toContain("Applied 1 image from the Set.");
    expect(calls.filter((call) => call.init.method === "POST")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Apply Set" })).toBeDisabled();
  });

  it("says which of a collection's images could not be saved, or why none were", async () => {
    let refused = false;
    const path = "/api/collections/12/art-sets";
    mockFetchRoutes({
      [path]: { sets: [summary({ kind: "collection" })] },
      [`${path}/5`]: ({ init }: FetchCall) => {
        if (init.method !== "POST") {
          return Response.json(contents([piece(), piece({ item_id: 2 })]));
        }
        if (refused) return Response.json({ detail: "Mediux is paused" }, { status: 400 });
        refused = true;
        return Response.json({ applied: 1, errors: ["Dark: No room left"] });
      },
    });
    renderWithQueryClient(ArtSetsPopup, {
      owner: { kind: "collection", id: 12 },
      onclose: vi.fn(),
    });
    const apply = await screen.findByRole("button", { name: "Apply Set" });
    await waitFor(() => expect(apply).toBeEnabled());

    await fireEvent.click(apply);
    await waitFor(() => expect(toastMessages()).toContain("Applied 1 image. Dark: No room left"));
    await waitFor(() => expect(apply).toBeEnabled());
    await fireEvent.click(apply);
    await waitFor(() => expect(toastMessages()).toContain("Mediux is paused"));
  });

  it("offers to ask again when Mediux does not answer", async () => {
    const outage = mockOutage({
      [SETS]: { sets: [summary()] },
      [`${SETS}/show/5`]: contents([piece()]),
    });
    renderWithQueryClient(ArtSetsPopup, { owner: item, onclose: vi.fn() });
    await screen.findByRole("button", { name: "Retry Sets" });
    outage.restore();
    await retryEach("Sets");
    expect(await screen.findByRole("img", { name: "Dark poster" })).toBeInTheDocument();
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
    renderWithQueryClient(ArtSetsPopup, { owner: item, onclose: vi.fn() });
    const retry = await screen.findByRole("button", { name: "Retry Set" });
    down = false;
    await fireEvent.click(retry);
    expect(await screen.findByRole("img", { name: "Dark poster" })).toBeInTheDocument();
  });
});
