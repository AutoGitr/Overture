import { beforeEach, describe, expect, it } from "vitest";
import type {
  CollectionDetail,
  CollectionRead,
  LibrarySectionRead,
} from "../../../../generated/rest/types.gen";
import { CollectionEditor } from "../../../../lib/features/collections/collectionEditor.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import {
  appSettings,
  collectionCapabilities,
  collectionDetail,
  collectionRule,
  mediaServers,
  mediaSummary,
} from "../../../helpers/fixtures";
import { heldRoute, mockFetchRoutes } from "../../../helpers/fetch";
import { settleConfirmation, toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

const movies: LibrarySectionRead = {
  id: "movies",
  title: "Movies",
  media_type: "movie",
  server_id: 1,
  count: 2,
};
const saga = collectionDetail({
  id: 12,
  title: "Saga",
  library_ids: ["movies"],
  member_ids: [1, 2],
  rule: collectionRule({ libraries: [] }),
});
const basics = {
  "/api/collections/defaults": {},
  "/api/collections/capabilities": collectionCapabilities(),
};

function editorOf(current: CollectionRead = saga, saved: CollectionDetail | null = saga) {
  return construct(
    () =>
      new CollectionEditor(
        () => current,
        () => saved,
        () => [movies],
      ),
  );
}

beforeEach(() => {
  queryClient.clear();
  notificationState.toasts = [];
  settingsState.load(
    appSettings({ media_servers: mediaServers("plex"), collections_supported: true }),
  );
});

describe("the form", () => {
  it("cannot be saved without a title and a group", () => {
    mockFetchRoutes(basics);
    const editor = editorOf();
    expect(editor.blocker).toBeNull();
    editor.collectionGroup = " ";
    expect(editor.blocker).toBe("Choose a group");
    editor.title = " ";
    expect(editor.blocker).toBe("Enter a title");
  });

  it("starts in no group for a collection that names none", () => {
    mockFetchRoutes(basics);
    expect(editorOf({ ...saga, collection_group: null }).collectionGroup).toBe("");
  });

  it("chooses the collection's libraries", () => {
    mockFetchRoutes(basics);
    const editor = editorOf();
    editor.setLibrary("movies", true);
    expect(editor.libraryIds).toEqual(["movies"]);
    editor.setLibrary("movies", false);
    expect(editor.libraryIds).toEqual([]);
  });

  it("takes an unlisted library to hold what the collection does, or movies", () => {
    mockFetchRoutes(basics);
    expect(editorOf({ ...saga, media_types: ["show"] }).typeOf("gone")).toBe("show");
    expect(editorOf({ ...saga, media_types: [] }).typeOf("gone")).toBe("movie");
  });

  it("starts over from the saved rule when reloaded", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections/12": { ...saga, rule: collectionRule({ minimum_items: 4 }) },
    });
    const editor = editorOf();
    editor.rule.minimum_items = 9;
    await editor.reload();
    expect(editor.rule.minimum_items).toBe(4);
  });

  it("keeps its rule when the reloaded collection has none", async () => {
    mockFetchRoutes({ ...basics, "/api/collections/12": { ...saga, rule: null } });
    const editor = editorOf();
    editor.rule.minimum_items = 9;
    await editor.reload();
    expect(editor.rule.minimum_items).toBe(9);
  });

  it("turns a smart collection regular once it spans no Plex library", () => {
    mockFetchRoutes(basics);
    const editor = editorOf();
    editor.setLibrary("movies", true);
    editor.rule.smart = true;
    editor.setLibrary("movies", false);
    expect(editor.smart).toBe(false);
  });

  it("previews its criteria as the saved collection's", async () => {
    const { calls } = mockFetchRoutes({
      ...basics,
      "/api/collections/preview": { libraries: [] },
    });
    editorOf().preview.run();
    await expect
      .poll(() => calls.find((call) => call.url === "/api/collections/preview"))
      .toBeDefined();
    const preview = calls.find((call) => call.url === "/api/collections/preview");
    expect(JSON.parse(String(preview?.init.body))).toMatchObject({ collection_id: 12 });
  });
});

describe("members", () => {
  it("finds titles to add only once something is searched", () => {
    mockFetchRoutes(basics);
    const editor = editorOf();
    const items = [
      mediaSummary({ id: 1, title: "Alien", library_id: "movies" }),
      mediaSummary({ id: 3, title: "Aliens", library_id: "movies" }),
    ];
    expect(editor.availableMembers(items)).toEqual([]);
    editor.memberSearch = "alien";
    expect(editor.availableMembers(items).map((item) => item.id)).toEqual([3]);
  });

  it("are unknown while the details load", () => {
    mockFetchRoutes(basics);
    expect(editorOf(saga, null).memberIds).toEqual([]);
  });

  it("stay put for a member already held or a move that goes nowhere", async () => {
    const { calls } = mockFetchRoutes(basics);
    const editor = editorOf();
    await expect(editor.addMember(1)).resolves.toBe(false);
    await expect(editor.moveMember(9, 0)).resolves.toBe(false);
    await expect(editor.moveMember(1, 0)).resolves.toBe(false);
    await expect(editor.moveMember(1, 2)).resolves.toBe(false);
    await expect(editor.moveMember(1, -1)).resolves.toBe(false);
    expect(calls.every((call) => call.init.method === "GET")).toBe(true);
  });

  it("take one change at a time and report a refused one", async () => {
    const change = heldRoute();
    const { calls } = mockFetchRoutes({ ...basics, "/api/collections/12/members": change.route });
    const editor = editorOf();
    const moving = editor.moveMember(1, 1);
    await expect.poll(() => editor.busy).toBe(true);
    await expect(editor.removeMember(1)).resolves.toBe(false);
    change.answer({ detail: "Refused" }, { status: 400 });
    await expect(moving).resolves.toBe(false);
    expect(calls.filter((call) => call.init.method === "PUT")).toHaveLength(1);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

describe("deletion", () => {
  it("leaves a set's collection to its set", async () => {
    mockFetchRoutes(basics);
    const editor = editorOf({ ...saga, generated_value: "1990" });
    await editor.delete();
    await editor.orphan();
    expect(editor.deleteBlocker).toBe("Its group's set made it; remove its value from the set");
    expect(notificationState.confirmRequest).toBeNull();
  });

  it("does not offer the server for a collection that is not on it", async () => {
    mockFetchRoutes(basics);
    const editor = editorOf({ ...saga, withheld: true });
    const deleting = editor.delete();
    const asked = await settleConfirmation(null);
    await deleting;
    expect(asked.choices?.[0]?.unavailable).toBe("It is not on Plex.");
    expect(editor.orphanBlocker).toBe("It is not on Plex; delete it instead");
  });

  it("names the servers that hold a copy", async () => {
    mockFetchRoutes(basics);
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
    const copy = { server_id: 2, server_collection_id: "7", library_ids: ["films"] };
    const editor = editorOf({ ...saga, copies: [copy] as unknown as CollectionRead["copies"] });
    expect(editor.holders).toBe("Jellyfin");
  });
});
