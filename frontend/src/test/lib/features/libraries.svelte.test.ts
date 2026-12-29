import { construct } from "../../helpers/render";
import { mockFetchRoutes, type FetchCall } from "../../helpers/fetch";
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
    settingsState.load(appSettings());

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
  settingsState.load(appSettings());
  expect(libraryScope({ title: "Movies", server_id: 1 })).toBe("Movies on Plex");
  expect(libraryScope({ title: "Films", server_id: 2 })).toBe("Films");
});

describe("CollectionOptions", () => {
  it("answers for a library the form does not span with what its media type offers", async () => {
    queryClient.clear();
    settingsState.load(appSettings());
    mockFetchRoutes({ "/api/collections/capabilities": collectionCapabilities() });
    const options = construct(() => new CollectionOptions());
    await expect.poll(() => options.forLibrary("gone", "movie")?.charts).toHaveLength(3);
    queryClient.clear();
  });

  it("offers movies on Jellyfin and shows on Plex together what each keeps", async () => {
    queryClient.clear();
    settingsState.load(appSettings());
    const [genre, year] = collectionCapabilities().fields;
    mockFetchRoutes({
      "/api/collections/capabilities": ({ url }: FetchCall) =>
        Response.json(
          collectionCapabilities(
            url.includes("media_type=movie")
              ? {
                  server_types: ["jellyfin"],
                  spans_libraries: true,
                  smart_orders: ["title.asc"],
                  fields: [{ ...genre!, smart: false }],
                }
              : { fields: [genre!, year!] },
          ),
        ),
    });
    const options = construct(() => new CollectionOptions());
    await expect
      .poll(() => options.shared(["movie", "show"]))
      .toMatchObject({
        server_types: ["jellyfin", "plex"],
        spans_libraries: false,
        smart_orders: ["title.asc"],
        // Jellyfin keeps it regular, so only Plex says what a smart one tests.
        fields: [{ field: genre!.field, smart: true }],
      });
    queryClient.clear();
  });

  it("offers what Plex tests in both movies and shows, as smart where both do", async () => {
    queryClient.clear();
    settingsState.load(appSettings());
    const [genre, year] = collectionCapabilities().fields;
    mockFetchRoutes({
      "/api/collections/capabilities": ({ url }: FetchCall) =>
        Response.json(
          collectionCapabilities({
            fields: [
              ...(url.includes("media_type=movie")
                ? [{ ...genre!, field: "edition" as const }]
                : []),
              { ...genre!, smart: true },
              { ...year!, smart: url.includes("media_type=movie") },
            ],
          }),
        ),
    });
    const options = construct(() => new CollectionOptions());
    await expect
      .poll(() => options.shared(["movie", "show"])?.fields.map((field) => field.smart))
      .toEqual([true, false]);
    queryClient.clear();
  });
});
