import { beforeEach, describe, expect, it } from "vitest";
import type {
  LibrarySectionRead,
  PresetListing,
  TmdbCollectionResponse,
} from "../../../../generated/rest/types.gen";
import {
  CollectionDraft,
  type PresetItem,
} from "../../../../lib/features/collections/collectionDraft.svelte";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import { franchiseCriteria } from "../../../../lib/utils/collections/collectionCriteria";
import {
  appSettings,
  collection,
  collectionCapabilities,
  collectionDetail,
  mediaServers,
} from "../../../helpers/fixtures";
import { heldRoute, mockFetchRoutes, type FetchCall } from "../../../helpers/fetch";
import { toastMessages } from "../../../helpers/notifications";
import { construct } from "../../../helpers/render";

const movies: LibrarySectionRead = {
  id: "movies",
  title: "Movies",
  media_type: "movie",
  server_id: 1,
  count: 2,
};
const shows: LibrarySectionRead = { ...movies, id: "shows", title: "Shows", media_type: "show" };
const seed = { tmdb_id: 10, title: "Star Wars" } as TmdbCollectionResponse;
const anything = { mode: "all", conditions: [], groups: [] };
const set = { dimension: "decade", library_ids: ["movies", "gone"] };
const basics = {
  "/api/collections/defaults": {},
  "/api/collections/capabilities": collectionCapabilities(),
  "/api/collections/presets": { generated_at: null, presets: [], error: null },
  "/api/collection-groups": [],
  "/api/collections": [],
};
const refused = () => Response.json({ detail: "Refused" }, { status: 400 });

/** A preset as the gallery lists it, with only the fields the form reads. */
const listing = {
  id: "mine",
  preset: null,
  file: {
    groups: [{ name: "Films", generator: null }],
    collections: [
      {
        title: "Loose",
        collection_group: null,
        criteria: { movie: anything },
        art: { background: { url: "https://example.org/loose.jpg" } },
      },
      { title: "Grouped", collection_group: "Films", criteria: { movie: anything }, art: null },
    ],
  },
} as unknown as PresetListing;

function item(name: string, kind: PresetItem["kind"] = "collection"): PresetItem {
  return { listing, kind, name };
}

function draftOver(
  libraries: LibrarySectionRead[] = [movies],
  seeded: TmdbCollectionResponse | null = null,
) {
  return construct(
    () =>
      new CollectionDraft(
        () => libraries,
        () => seeded,
      ),
  );
}

/** A draft of a set, once what its libraries can split by has loaded. */
async function setDraft() {
  const draft = draftOver();
  await expect.poll(() => draft.set.dimensions).not.toHaveLength(0);
  draft.selectKind("set");
  return draft;
}

beforeEach(async () => {
  queryClient.clear();
  notificationState.toasts = [];
  settingsState.load(appSettings());
  await navigate("/collections/new");
});

describe("a new collection", () => {
  it("starts a franchise in the only movie library, and any other library empty", () => {
    mockFetchRoutes(basics);
    const draft = draftOver([movies, shows], seed);
    expect(draft.title).toBe("Star Wars");
    expect(draft.rule.libraries).toEqual([
      { library_id: "movies", criteria: franchiseCriteria(10) },
    ]);
    draft.setLibrary("shows", true);
    expect(draft.rule.libraries[1]?.criteria.conditions).toEqual([]);
    expect(draft.typeOf("gone")).toBe("movie");
  });

  it("can be smart with movies on Jellyfin and shows on Plex", async () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));
    mockFetchRoutes({
      ...basics,
      "/api/collections/capabilities": ({ url }: FetchCall) =>
        Response.json(
          url.includes("media_type=movie")
            ? collectionCapabilities({ server_types: ["jellyfin"], smart_orders: ["title.asc"] })
            : collectionCapabilities(),
        ),
    });
    const draft = draftOver([{ ...movies, server_id: 2 }, shows]);
    draft.setLibrary("movies", true);
    await expect.poll(() => draft.orders).toContain("title.asc");
    expect(draft.plex).toBe(false);
    draft.setLibrary("shows", true);
    await expect.poll(() => draft.plex).toBe(true);
    expect(draft.mixedServers).toBe(true);
    draft.rule.order_type = "custom";

    draft.switchKind(true);

    expect(draft.smart).toBe(true);
    expect(draft.orders).toEqual(["title.asc"]);
    expect(draft.rule.order_type).toBeNull();
  });

  it("says when the group it joins is a set", async () => {
    mockFetchRoutes({ ...basics, "/api/collection-groups": [{ name: "Decades", set }] });
    const draft = draftOver();
    expect(draft.groupHint).toBeNull();
    draft.collectionGroup = "decades";
    await expect.poll(() => draft.groupHint).toContain('"Decades" is a set that splits by decade');
    expect(draft.setNotices).toEqual([]);
  });

  it("is saved once, however often it is asked to", async () => {
    const creation = heldRoute();
    const { calls } = mockFetchRoutes({ ...basics, "/api/collections": creation.route });
    const draft = draftOver();
    const saving = draft.save();
    await expect.poll(() => draft.busy).toBe(true);
    await expect(draft.save()).resolves.toBe(false);
    await draft.addPresets([item("Loose")]);
    creation.answer(collectionDetail({ id: 12, title: "Saga" }));
    await expect(saving).resolves.toBe(true);
    expect(
      calls.filter((call) => call.init.method === "POST" && call.url === "/api/collections"),
    ).toHaveLength(1);
  });

  it("opens though its art failed, and says so", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections": () => Response.json(collectionDetail({ id: 12, title: "Loose" })),
      "/api/collections/12/art/background": refused,
    });
    const draft = draftOver();
    draft.applyPreset(item("Loose"));
    await expect(draft.save()).resolves.toBe(true);
    await expect.poll(() => route.pathname).toContain("/collections/12-loose");
    expect(toastMessages()).toEqual(['"Loose" was saved, but not its art: Refused']);
  });

  it("stays saved when following its preset fails, and says so", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections": () => Response.json(collectionDetail({ id: 12, title: "Loose" })),
      "/api/collections/12/art/background": {},
      "/api/collections/presets/uses": refused,
    });
    const draft = draftOver();
    const published = { ...listing, preset: {} } as PresetListing;
    draft.applyPreset({ ...item("Loose"), listing: published });
    await expect(draft.save()).resolves.toBe(true);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

describe("a new set", () => {
  it("is named after what it splits by, unless a group was typed", async () => {
    mockFetchRoutes(basics);
    const draft = await setDraft();
    expect(draft.collectionGroup).toBe("Decades");
    draft.collectionGroup = "";
    expect(draft.setGroup).toBe("Decades");
    draft.collectionGroup = "By kind";
    draft.title = "Kept";
    draft.selectKind("collection");
    expect(draft.title).toBe("Kept");
    draft.selectKind("set");
    const genres = draft.set.dimensions.find((entry) => entry.dimension === "genre")!;
    draft.chooseDimension(genres);
    expect(draft.collectionGroup).toBe("By kind");
    expect(draft.set.generator?.dimension).toBe("genre");
  });

  it("cannot be saved without a group name", () => {
    mockFetchRoutes({ ...basics, "/api/collections/capabilities": refused });
    const draft = draftOver();
    draft.selectKind("set");
    expect(draft.setNotices).toEqual([]);
    expect(draft.blocker).toBe("Name the set's group");
  });

  it("cannot take the name kept for unmanaged collections", async () => {
    mockFetchRoutes(basics);
    const draft = await setDraft();
    draft.collectionGroup = "unmanaged";
    expect(draft.blocker).toBe('"unmanaged" is reserved');
  });

  it("names the libraries and the split of the set its group already is", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collection-groups": [{ name: "Mine", set }],
    });
    const draft = await setDraft();
    draft.collectionGroup = "Mine";
    await expect
      .poll(() => draft.setNotices[0]?.message)
      .toContain("It splits Movies, gone by decades.");
  });

  it("says how many collections its group already holds", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections": [
        collection({ id: 1, collection_group: "Films" }),
        collection({ id: 2, collection_group: "Decades" }),
        collection({ id: 3, collection_group: "films" }),
        collection({ id: 4, collection_group: null, managed: false }),
        collection({ id: 5, collection_group: null }),
      ],
    });
    const draft = await setDraft();
    await expect
      .poll(() => draft.setNotices[0]?.title)
      .toBe('"Decades" already holds a collection');
    draft.collectionGroup = "Films";
    expect(draft.setNotices[0]?.title).toBe('"Films" already holds 2 collections');
  });

  it("reports why it could not be saved", async () => {
    mockFetchRoutes({ ...basics, "/api/collection-groups/Decades": refused });
    const draft = await setDraft();
    await expect(draft.save()).resolves.toBe(false);
    expect(toastMessages()).toEqual(["Refused"]);
  });
});

describe("a collections file", () => {
  it("must be one Overture exported", async () => {
    mockFetchRoutes({ ...basics, "/api/collections/presets/file": refused });
    const draft = draftOver();
    await draft.loadFile(new File(["no JSON"], "notes.txt"));
    expect(toastMessages()).toEqual(["notes.txt is not a collections file exported from Overture"]);
    await draft.loadFile(new File(["{}"], "empty.json"));
    expect(toastMessages()).toEqual(["Refused"]);
    expect(draft.file).toBeNull();
  });
});

describe("presets", () => {
  it("fill the form only with what their file holds", () => {
    mockFetchRoutes(basics);
    const draft = draftOver([movies, shows]);
    draft.applyPreset(item("Gone"));
    draft.applyPreset(item("Gone", "set"));
    expect(draft.title).toBe("");
    draft.applyPreset(item("Loose"));
    expect(draft.title).toBe("Loose");
    expect(draft.collectionGroup).toBe("");
    expect(draft.presetGroup).toBeNull();
    expect(draft.rule.libraries.map((entry) => entry.library_id)).toEqual(["movies"]);
    draft.applyPreset(item("Grouped"));
    expect(draft.presetGroup?.name).toBe("Films");
  });

  it("that need more than choosing them are named, and nothing is opened", async () => {
    mockFetchRoutes(basics);
    await draftOver().addPresets([item("Loose")]);
    expect(route.pathname).toBe("/collections/new");
    expect(toastMessages()[0]).toBe(
      "Added 0 preset collections and sets. 1 failed: Loose: Choose a group, so choose it alone to finish it",
    );
  });
});
