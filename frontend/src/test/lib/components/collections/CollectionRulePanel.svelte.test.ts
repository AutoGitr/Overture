import { fireEvent, screen, waitFor } from "@testing-library/svelte";
import { beforeEach, describe, expect, it } from "vitest";
import type { FilterGroupOutput, LibrarySectionRead } from "../../../../generated/rest/types.gen";
import CollectionRulePanel from "../../../../lib/components/collections/CollectionRulePanel.svelte";
import { CollectionEditor } from "../../../../lib/features/collections/collectionEditor.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { mockFetchRoutes, sent } from "../../../helpers/fetch";
import {
  appSettings,
  collectionCapabilities,
  collectionDetail,
  collectionRule,
  mediaServers,
} from "../../../helpers/fixtures";
import { construct, renderWithQueryClient } from "../../../helpers/render";

const movies: LibrarySectionRead = {
  id: "movies",
  title: "Movies",
  media_type: "movie",
  server_id: 1,
  count: 3,
};
const criteria = (field: "plays" | "year"): FilterGroupOutput => ({
  mode: "all",
  conditions: [{ kind: "field", field, operator: "is", value: 1 }],
  groups: [],
});

/** The panel of a saved collection whose criteria test *field* in the libraries *ids*. */
function show(
  ids: string[],
  routes: Record<string, unknown> = {},
  field: "plays" | "year" = "year",
) {
  const { calls } = mockFetchRoutes({
    "/api/collections/defaults": {},
    "/api/collections/capabilities": collectionCapabilities(),
    "/api/collections/recommend-kind": { kind: "regular", reason: "" },
    ...routes,
  });
  const libraries = [movies, { ...movies, id: "films", title: "Films", server_id: 2 }];
  const saved = collectionDetail({
    id: 12,
    library_ids: ids,
    rule: collectionRule({
      libraries: ids.map((library_id) => ({ library_id, criteria: criteria(field) })),
    }),
  });
  const editor = construct(
    () =>
      new CollectionEditor(
        () => saved,
        () => saved,
        () => libraries,
      ),
  );
  renderWithQueryClient(CollectionRulePanel, { editor, libraries });
  return { calls, editor };
}

function matched(result: { member_count: number; members: string[]; tmdb_unread: number }) {
  return { "/api/collections/preview": { libraries: [{ library_id: "movies", ...result }] } };
}

describe("CollectionRulePanel", () => {
  beforeEach(() => {
    queryClient.clear();
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
  });

  it("marks each library with its server, naming one not listed by its ID", () => {
    show(["films", "gone"], {}, "plays");
    const [first, second] = screen
      .getAllByRole("group")
      .filter((group) => group.classList.contains("criteria"));
    expect(first).toHaveAttribute("data-tone", "jellyfin");
    expect(second).not.toHaveAttribute("data-tone");
    expect(screen.getByText(/cannot be tested for Films on Jellyfin/)).toBeInTheDocument();
    expect(screen.getByText(/cannot be tested for gone/)).toBeInTheDocument();
  });

  it("suggests the kind the criteria suit, until it is chosen", async () => {
    const { editor } = show(["movies"], {
      "/api/collections/recommend-kind": { kind: "regular", reason: "Plex cannot test lists." },
    });
    await waitFor(() => expect(editor.plex).toBe(true));
    editor.switchKind(true);
    expect(
      await screen.findByText("A regular collection suits these criteria"),
    ).toBeInTheDocument();
    await fireEvent.click(screen.getByRole("button", { name: "Switch to regular" }));
    expect(editor.smart).toBe(false);
    expect(screen.queryByText(/suits these criteria/)).toBeNull();
  });

  it.each([
    [1, "has", "it"],
    [2, "have", "them"],
  ])("counts what a preview matched, and the %i it has no facts of", async (unread, verb, them) => {
    show(["movies"], matched({ member_count: 9, members: ["First"], tmdb_unread: unread }));
    await fireEvent.click(screen.getByRole("button", { name: "Preview members" }));
    expect(await screen.findByText("9 members: First, ...")).toBeInTheDocument();
    expect(screen.getByRole("note")).toHaveTextContent(`${verb} no TMDB facts yet`);
    expect(screen.getByRole("note")).toHaveTextContent(`cannot match ${them}.`);
  });

  it("previews the saved collection's criteria as they are, not as they were", async () => {
    const { calls, editor } = show(
      ["movies"],
      matched({ member_count: 0, members: [], tmdb_unread: 0 }),
    );
    await fireEvent.click(screen.getByRole("button", { name: "Preview members" }));
    expect(await screen.findByText("0 members")).toBeInTheDocument();
    expect(sent(calls, "/api/collections/preview")).toMatchObject({ collection_id: 12 });

    editor.rule.limit = 5;
    await waitFor(() => expect(screen.queryByText("0 members")).toBeNull());
    editor.rule.limit = null;
    expect(await screen.findByText("0 members")).toBeInTheDocument();
  });

  it("says why the preview failed", async () => {
    show(["movies"], {
      "/api/collections/preview": () => Response.json({ detail: "Plex is away" }, { status: 502 }),
    });
    await fireEvent.click(screen.getByRole("button", { name: "Preview members" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Plex is away");
  });
});
