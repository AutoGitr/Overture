import { beforeEach, describe, expect, it } from "vitest";
import type {
  AddedCollection,
  LibrarySectionRead,
  TmdbCollectionResponse,
} from "../../../../generated/rest/types.gen";
import {
  CollectionDraft,
  type PresetChoice,
} from "../../../../lib/features/collections/collectionDraft.svelte";
import { getCollectionGroupPolicyOptions } from "../../../../generated/rest/@tanstack/svelte-query.gen";
import { DEFAULT_COLLECTION_RULE, DEFAULT_GROUP_POLICY } from "../../../../generated/settings";
import { queryClient } from "../../../../lib/rest/queryClient";
import { navigate, route } from "../../../../lib/router/routes";
import { notificationState } from "../../../../lib/stores/notificationState.svelte";
import { settingsState } from "../../../../lib/stores/settingsState.svelte";
import {
  emptyGroup,
  franchiseCriteria,
} from "../../../../lib/utils/collections/collectionCriteria";
import {
  addedCollection,
  appSettings,
  collection,
  collectionCapabilities,
  mediaServers,
} from "../../../helpers/fixtures";
import { heldRoute, mockFetchRoutes, sent, type FetchCall } from "../../../helpers/fetch";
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
const set = { dimension: "decade", library_ids: ["movies", "gone"] };
const basics = {
  "/api/collections/defaults": {},
  "/api/collections/capabilities": collectionCapabilities(),
  "/api/collections/presets": { generated_at: null, presets: [], error: null },
  "/api/collection-groups": [],
  "/api/collections": [],
};
const saved = addedCollection({ name: "Loose" });
const refused = () => Response.json({ detail: "Refused" }, { status: 400 });

/** What creating *items* answers; reading the collections gives none. */
function creation(...items: Partial<AddedCollection>[]) {
  return ({ init }: FetchCall) => Response.json(init.method === "POST" ? { items } : []);
}

/** A preset's collection as its form reads it. */
function choice(title: string, group: string | null = null): PresetChoice {
  return {
    key: title,
    listing: { id: "mine", preset: null, items: [], setup: [] },
    name: title,
    addition: {
      kind: "collection",
      title,
      collection_group: group,
      tmdb_collection_id: 7,
      rule: {
        ...DEFAULT_COLLECTION_RULE,
        minimum_items: 4,
        libraries: [{ library_id: "movies", criteria: emptyGroup() }],
      },
      source: null,
      source_group: null,
      preset_id: null,
    },
  };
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
    const held = heldRoute();
    const { calls } = mockFetchRoutes({ ...basics, "/api/collections": held.route });
    const draft = draftOver();
    const saving = draft.save();
    await expect.poll(() => draft.busy).toBe(true);
    await expect(draft.save()).resolves.toBe(false);
    await draft.addPresets([choice("Loose")]);
    held.answer({ items: [{ ...saved, name: "Saga" }] });
    await expect(saving).resolves.toBe(true);
    expect(
      calls.filter((call) => call.init.method === "POST" && call.url === "/api/collections"),
    ).toHaveLength(1);
  });

  it("opens though its art failed, and says so", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections": creation({ ...saved, art_error: "poster: Refused" }),
    });
    await expect(draftOver().save()).resolves.toBe(true);
    await expect.poll(() => route.pathname).toContain("/collections/12-loose");
    expect(toastMessages()).toEqual(['"Loose" was saved, but not its art: poster: Refused']);
  });

  it("stays on the form when it is refused, saying why", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections": creation({ ...saved, collection_id: null, error: "That title is taken" }),
    });
    await expect(draftOver().save()).resolves.toBe(false);
    expect(route.pathname).toBe("/collections/new");
    expect(toastMessages()).toEqual(["That title is taken"]);
  });

  it("leaves no older settings of the group it joined to edit", async () => {
    mockFetchRoutes({ ...basics, "/api/collections": creation(saved) });
    const { queryKey } = getCollectionGroupPolicyOptions({ path: { name: "Films" } });
    queryClient.setQueryData(queryKey, DEFAULT_GROUP_POLICY);
    await draftOver().save();
    expect(queryClient.getQueryData(queryKey)).toBeUndefined();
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
    mockFetchRoutes({
      ...basics,
      "/api/collections": ({ init }: FetchCall) =>
        init.method === "POST" ? refused() : Response.json([]),
    });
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

describe("a preset", () => {
  it("fills the form, which can be anything before", async () => {
    mockFetchRoutes(basics);
    const draft = await setDraft();
    draft.applyPreset(choice("Loose"));
    expect(draft.kind).toBe("collection");
    expect(draft.title).toBe("Loose");
    expect(draft.collectionGroup).toBe("");
    expect(draft.tmdbCollectionId).toBe(7);
    expect(draft.rule.minimum_items).toBe(4);
    draft.applyPreset(choice("Grouped", "Films"));
    expect(draft.collectionGroup).toBe("Films");
  });

  it("is itself unchanged by what the form then changes", () => {
    mockFetchRoutes(basics);
    const draft = draftOver();
    const preset = choice("Loose");
    draft.applyPreset(preset);
    draft.rule.minimum_items = 9;
    draft.setLibrary("movies", false);
    expect(preset).toEqual(choice("Loose"));
  });

  it("is not where a set comes from once the form makes one instead", async () => {
    const { calls } = mockFetchRoutes({
      ...basics,
      "/api/collections": creation({ ...saved, name: "Decades", collection_id: null }),
    });
    const draft = await setDraft();
    draft.applyPreset(choice("Loose"));
    draft.selectKind("set");
    await expect(draft.save()).resolves.toBe(true);
    expect(sent(calls, "/api/collections")).toEqual({
      items: [{ kind: "set", group: "Decades", policy: $state.snapshot(draft.set.current) }],
    });
  });
});

describe("several presets", () => {
  const presets = [choice("Loose"), choice("Grouped", "Films")];

  it("open the one group they all joined", async () => {
    mockFetchRoutes({ ...basics, "/api/collections": creation(saved, saved) });
    await draftOver().addPresets(presets);
    await expect.poll(() => route.pathname).toBe("/collections/groups/Films");
    expect(toastMessages()).toEqual([
      "Added 2 preset collections and sets. Sync to put them on the server.",
    ]);
  });

  it("that are all refused are named, and nothing is opened", async () => {
    mockFetchRoutes({
      ...basics,
      "/api/collections": creation({ error: "Choose a group" }, { error: "That title is taken" }),
    });
    await draftOver().addPresets(presets);
    expect(route.pathname).toBe("/collections/new");
    expect(toastMessages()).toEqual([
      "Added 0 preset collections and sets. 2 failed: Loose: Choose a group; Grouped: That title is taken",
    ]);
  });
});
