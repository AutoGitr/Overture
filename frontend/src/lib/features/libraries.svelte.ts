import { createQueries, createQuery, keepPreviousData } from "@tanstack/svelte-query";
import {
  getCollectionCapabilitiesOptions,
  getLibrariesOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CollectionCapabilities,
  LibrarySectionRead,
  MediaServerRead,
  MediaType,
} from "../../generated/rest/types.gen";
import { onPlex } from "../utils/collections/collectionCriteria";
import { settingsState } from "../stores/settingsState.svelte";

/** Every library of every server, of either media type. Create during initialisation. */
export function allLibraries(enabled: () => boolean = () => true) {
  return createQuery(() => ({ ...getLibrariesOptions(), enabled: enabled() }));
}

/**
 * *entries* in the order the servers list their libraries, movies first, whatever
 * order they were chosen in; a library no server lists any more goes last.
 */
export function inLibraryOrder<T>(
  libraries: readonly LibrarySectionRead[],
  entries: readonly T[],
  libraryId: (entry: T) => string,
): T[] {
  const position = (entry: T) => {
    const index = libraries.findIndex((library) => library.id === libraryId(entry));
    return index === -1 ? libraries.length : index;
  };
  return entries.toSorted((a, b) => position(a) - position(b));
}

/** The libraries of one media server, in the order it lists them. */
export type ServerLibraries<T> = {
  server: MediaServerRead;
  /** What names the group: the server's title when several are configured, else empty. */
  label: string;
  libraries: T[];
};

/** *libraries* grouped by their server, in the order MEDIA_SERVERS lists the servers. */
export function librariesByServer<T extends { server_id: number }>(
  libraries: readonly T[],
): ServerLibraries<T>[] {
  return settingsState.servers
    .map((server) => ({
      server,
      label: settingsState.multipleServers ? server.title : "",
      libraries: libraries.filter((library) => library.server_id === server.id),
    }))
    .filter((group) => group.libraries.length > 0);
}

/** Whether any of *ids* is a Plex library, the one server with smart collections. */
export function spansPlex(
  libraries: readonly LibrarySectionRead[],
  ids: readonly string[],
): boolean {
  return libraries.some(
    (library) =>
      ids.includes(library.id) && settingsState.server(library.server_id)?.type === "plex",
  );
}

/** Name a library with its server, as a message says what it tests: "Movies on Plex". */
export function libraryScope(library: { title: string; server_id: number }): string {
  const server = settingsState.server(library.server_id);
  return server ? `${library.title} on ${server.title}` : library.title;
}

/** Name the libraries *ids* picks, as users know them, in a sentence; unknown ones by ID. */
export function librarySummary(
  ids: readonly string[],
  libraries: readonly { id: string; title: string; server_id: number }[],
): string {
  return ids
    .map((id) => {
      const library = libraries.find((each) => each.id === id);
      return library ? settingsState.libraryLabel(library) : id;
    })
    .join(", ");
}

/** A library a collection spans, by Overture's ID, and what it holds. */
export type ChosenLibrary = {
  id: string;
  media_type: MediaType;
};

/**
 * What collections can do, by media type, on the servers of the libraries
 * they span (every configured server without any): their fields and sources
 * differ. Each library's own server decides what its criteria can test.
 */
export class CollectionOptions {
  private readonly libraries: () => readonly ChosenLibrary[];
  private readonly movie;
  private readonly show;
  private readonly byLibrary;

  constructor(libraries: () => readonly ChosenLibrary[] = () => []) {
    this.libraries = libraries;
    this.movie = this.query("movie");
    this.show = this.query("show");
    this.byLibrary = createQueries(() => ({
      queries: this.libraries().map((library) => ({
        ...getCollectionCapabilitiesOptions({
          query: { media_type: library.media_type, library_ids: [library.id] },
        }),
        enabled: settingsState.hasServers,
      })),
    }));
  }

  private query(media_type: MediaType) {
    return createQuery(() => {
      const ids = this.libraries()
        .filter((library) => library.media_type === media_type)
        .map((library) => library.id);
      return {
        ...getCollectionCapabilitiesOptions({
          query: { media_type, library_ids: ids.length > 0 ? ids : undefined },
        }),
        // Choosing a library asks again; the form keeps its fields meanwhile.
        placeholderData: keepPreviousData,
        enabled: settingsState.hasServers,
      };
    });
  }

  for(mediaType: MediaType) {
    return mediaType === "show" ? this.show : this.movie;
  }

  /** What one of the libraries' server lets its collections test. */
  forLibrary(libraryId: string, mediaType: MediaType): CollectionCapabilities | undefined {
    const index = this.libraries().findIndex((library) => library.id === libraryId);
    return (index === -1 ? undefined : this.byLibrary[index]?.data) ?? this.for(mediaType).data;
  }

  /** What collections holding all of *mediaTypes* can do; movies when there are none. */
  shared(mediaTypes: readonly MediaType[]): CollectionCapabilities | undefined {
    const [first = "movie", ...rest] = mediaTypes;
    let shared = this.for(first).data;
    for (const mediaType of rest) {
      const other = this.for(mediaType).data;
      shared = shared && other ? commonCapabilities(shared, other) : undefined;
    }
    return shared;
  }
}

/** What two media types' collections both offer. */
function commonCapabilities(
  a: CollectionCapabilities,
  b: CollectionCapabilities,
): CollectionCapabilities {
  const within = <T>(mine: T[], theirs: T[], same: (x: T, y: T) => boolean) =>
    mine.filter((entry) => theirs.some((other) => same(entry, other)));
  return {
    server_types: [...new Set([...a.server_types, ...b.server_types])],
    spans_libraries: a.spans_libraries && b.spans_libraries,
    orders: a.orders.filter((order) => b.orders.includes(order)),
    smart_orders: a.smart_orders.filter((order) => b.smart_orders.includes(order)),
    fields: a.fields.flatMap((field) => {
      const other = b.fields.find((entry) => entry.field === field.field);
      if (!other) return [];
      // Libraries off Plex keep the collection regular, so only Plex's have a say.
      const smart =
        onPlex(a) && onPlex(b) ? field.smart && other.smart : field.smart || other.smart;
      return [{ ...field, smart }];
    }),
    sources: within(a.sources, b.sources, (x, y) => x.type === y.type),
    dimensions: within(a.dimensions, b.dimensions, (x, y) => x.dimension === y.dimension),
    charts: a.charts.filter((chart) => b.charts.includes(chart)),
  };
}
