import { construct } from "../../helpers/render";
import { mockFetchRoutes } from "../../helpers/fetch";
import { queryClient } from "../../../lib/rest/queryClient";
import { afterEach, describe, expect, it } from "vitest";
import { settingsState } from "../../../lib/stores/settingsState.svelte";
import {
  librariesByServer,
  librarySummary,
  CollectionOptions,
  inLibraryOrder,
  libraryScope,
} from "../../../lib/features/libraries.svelte";
import { appSettings, mediaServers, collectionCapabilities } from "../../helpers/fixtures";

const libraries = [
  { id: "2:films", title: "Films", server_id: 2 },
  { id: "1:movies", title: "Movies", server_id: 1 },
  { id: "1:shows", title: "Shows", server_id: 1 },
];

afterEach(() => settingsState.reset());

describe("librariesByServer", () => {
  it("groups libraries under their server in the order MEDIA_SERVERS lists them", () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));

    expect(
      librariesByServer(libraries).map((group) => [
        group.label,
        group.libraries.map((library) => library.title),
      ]),
    ).toEqual([
      ["Plex", ["Movies", "Shows"]],
      ["Jellyfin", ["Films"]],
    ]);
  });

  it("leaves the group unnamed when one server is configured", () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex") }));

    expect(librariesByServer(libraries)).toEqual([
      expect.objectContaining({ label: "", libraries: libraries.slice(1) }),
    ]);
  });
});

describe("librarySummary", () => {
  it("names each library after its server when several are configured, unknown ones by ID", () => {
    settingsState.load(appSettings({ media_servers: mediaServers("plex", "jellyfin") }));

    expect(librarySummary(["2:films", "gone"], libraries)).toBe("Jellyfin · Films, gone");
  });
});

it("orders entries as the servers list their libraries, with unlisted ones last", () => {
  const listed = libraries.map((library) => ({
    ...library,
    media_type: "movie" as const,
    count: 1,
  }));
  expect(inLibraryOrder(listed, ["gone", "1:shows", "2:films"], (id) => id)).toEqual([
    "2:films",
    "1:shows",
    "gone",
  ]);
});

it("names a library with its server, or alone when that is not configured", () => {
  settingsState.load(appSettings({ media_servers: mediaServers("plex") }));
  expect(libraryScope({ title: "Movies", server_id: 1 })).toBe("Movies on Plex");
  expect(libraryScope({ title: "Films", server_id: 2 })).toBe("Films");
});

describe("CollectionOptions", () => {
  it("answers for a library the form does not span with what its media type offers", async () => {
    queryClient.clear();
    settingsState.load(appSettings({ collections_supported: true }));
    mockFetchRoutes({ "/api/collections/capabilities": collectionCapabilities({ arr: false }) });
    const options = construct(() => new CollectionOptions());
    await expect.poll(() => options.forLibrary("gone", "movie")?.charts).toHaveLength(3);
    await expect.poll(() => options.shared(["movie", "show"])?.arr).toBe(false);
    queryClient.clear();
  });
});
