import { route } from "../../../../lib/router/routes";
import { fireEvent, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import CollectionMembers from "../../../../lib/components/collections/CollectionMembers.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import type { CollectionEditor } from "../../../../lib/features/collections/collectionEditor.svelte";
import {
  appSettings,
  collectionDetail,
  mediaSummary,
  mediaServers,
} from "../../../helpers/fixtures";
import { renderWithQueryClient } from "../../../helpers/render";

describe("CollectionMembers", () => {
  afterEach(() => settingsState.reset());

  it("groups members by library as the libraries are listed: movies, then shows", async () => {
    settingsState.load(appSettings());
    // The libraries come movies first, then by title, as the server lists them.
    const libraries = [
      { id: "a", title: "Anime Films", media_type: "movie" as const, server_id: 1, count: 1 },
      { id: "m", title: "Movies", media_type: "movie" as const, server_id: 1, count: 1 },
      { id: "s", title: "Series", media_type: "show" as const, server_id: 1, count: 1 },
    ];
    const items = [
      mediaSummary({ id: 1, title: "Show", media_type: "show", library_id: "s" }),
      mediaSummary({ id: 2, title: "Film", library_id: "m" }),
      mediaSummary({ id: 3, title: "Anime", library_id: "a" }),
    ];
    // The collection names its libraries and members in another order.
    const editor = {
      memberIds: [1, 2, 3],
      collection: collectionDetail({
        member_ids: [1, 2, 3],
        library_ids: ["s", "m", "a"],
        child_count: 3,
      }),
      manualMembersAllowed: false,
      availableMembers: () => [],
      busy: false,
    } as unknown as CollectionEditor;

    renderWithQueryClient(CollectionMembers, { editor, libraryItems: items, libraries });

    expect(
      screen
        .getAllByRole("region", { name: / members$/ })
        .map((group) => group.getAttribute("aria-label"))
        .filter((label) => label !== "Collection members"),
    ).toEqual(["Anime Films members", "Movies members", "Series members"]);
  });

  it("heads each server's libraries with its name when several servers are configured", async () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
    const libraries = [
      { id: "p", title: "Movies", media_type: "movie" as const, server_id: 1, count: 1 },
      { id: "j", title: "Movies", media_type: "movie" as const, server_id: 2, count: 1 },
    ];
    const editor = {
      memberIds: [1, 2],
      collection: collectionDetail({ member_ids: [1, 2], library_ids: ["j", "p"], child_count: 2 }),
      manualMembersAllowed: false,
      availableMembers: () => [],
      busy: false,
    } as unknown as CollectionEditor;
    const items = [
      mediaSummary({ id: 1, title: "Jelly film", library_id: "j" }),
      mediaSummary({ id: 2, title: "Plex film", library_id: "p" }),
    ];

    renderWithQueryClient(CollectionMembers, { editor, libraryItems: items, libraries });

    expect(screen.getAllByRole("heading", { level: 4 }).map((h) => h.textContent)).toEqual([
      "Plex",
      "Movies",
      "Jellyfin",
      "Movies",
    ]);
    expect(screen.getByRole("region", { name: "Jellyfin · Movies members" })).toBeInTheDocument();
  });

  function show(overrides: Partial<CollectionEditor> = {}, server = 1) {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
    const editor = $state({
      memberIds: [1, 2],
      collection: collectionDetail({ member_ids: [1, 2], library_ids: ["m"], child_count: 2 }),
      manualMembersAllowed: true,
      memberSearch: "",
      draggingMemberId: null,
      moveMember: vi.fn(),
      availableMembers: () => [],
      busy: false,
      ...overrides,
    }) as unknown as CollectionEditor;
    renderWithQueryClient(CollectionMembers, {
      editor,
      libraryItems: [
        mediaSummary({ id: 1, title: "First", library_id: "m", year: 1999 }),
        mediaSummary({ id: 2, title: "Second", library_id: "m", year: null }),
      ],
      libraries: [{ id: "m", title: "Movies", media_type: "movie", server_id: server, count: 2 }],
    });
    return editor;
  }

  it("drags a member with its ID, and leaves it where it is when dropped on itself", async () => {
    const editor = show();
    const dataTransfer = { effectAllowed: "", setData: vi.fn() };
    const handle = screen.getByRole("button", { name: "Drag First to reorder" });
    const [first, second] = screen.getAllByRole("listitem");

    await fireEvent.dragStart(handle, { dataTransfer });
    expect(dataTransfer.effectAllowed).toBe("move");
    expect(dataTransfer.setData).toHaveBeenCalledWith("text/plain", "1");
    expect(await fireEvent.dragOver(first!)).toBe(false);
    await fireEvent.drop(first!);
    expect(editor.moveMember).not.toHaveBeenCalled();

    await fireEvent.dragStart(handle);
    await fireEvent.dragEnd(handle);
    await fireEvent.drop(second!);
    expect(editor.moveMember).not.toHaveBeenCalled();
  });

  it("takes no drops where the server keeps no order", async () => {
    const editor = show({}, 2);
    const row = screen.getAllByRole("listitem")[0]!;
    expect(await fireEvent.dragOver(row)).toBe(true);
    expect(await fireEvent.drop(row)).toBe(true);
    expect(editor.moveMember).not.toHaveBeenCalled();
  });

  it("opens a member, and names the year of each title found", async () => {
    show({
      memberSearch: "th",
      availableMembers: () => [
        mediaSummary({ id: 3, title: "Third", year: 2001 }),
        mediaSummary({ id: 4, title: "Fourth", year: null }),
      ],
    });
    expect(screen.getByRole("button", { name: "Add Third (2001)" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Add Fourth" })).toBeInTheDocument();

    await fireEvent.click(screen.getByRole("button", { name: "First (1999)" }));
    await expect.poll(() => route.pathname).toContain("/movies/1-");
  });
});
