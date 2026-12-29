import { createQuery, type CreateQueryResult } from "@tanstack/svelte-query";
import { getCollectionDefaultsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import { SvelteMap, SvelteSet } from "svelte/reactivity";
import type {
  CollectionDefaults,
  CollectionWrite,
  CollectionDimensionRead,
  CollectionGeneratorOutput,
  CustomSetValueOutput,
  FilterGroupOutput,
  LibrarySectionRead,
  MediaType,
} from "../../../generated/rest/types.gen";
import {
  availableFields,
  availableOrders,
  emptyGroup,
  onPlex,
  type CriteriaTarget,
} from "../../utils/collections/collectionCriteria";
import { CollectionOptions as Capabilities, libraryScope, spansPlex } from "../libraries.svelte";
import { listOf } from "../../utils/plural";
import { settingsState } from "../../stores/settingsState.svelte";
import { MEDIA_TYPES, type DEFAULT_COLLECTION_RULE } from "../../../generated/settings";

/** What takes requests and tags for each media type's titles. */
export const ARR_NAMES = { movie: "Radarr", show: "Sonarr" } as const satisfies Record<
  MediaType,
  string
>;

/** The configured Radarr and Sonarr that take titles of *mediaTypes*, or null without any. */
export function arrNames(mediaTypes: readonly MediaType[]): string | null {
  const { radarr_configured: movie, sonarr_configured: show } = settingsState.current;
  const configured = { movie, show };
  return (
    listOf(mediaTypes.filter((type) => configured[type]).map((type) => ARR_NAMES[type])) || null
  );
}

/** What a new collection form creates. */
export type DraftKind = "collection" | "set";

/** A collection's rule as its form edits it, without the outcome of its last sync. */
export type EditedRule = typeof DEFAULT_COLLECTION_RULE;

/** What any of these forms edits: how collections are kept, on the libraries it spans. */
export abstract class PolicyForm {
  /** What a choice left at Default falls back to. */
  abstract readonly defaults: CreateQueryResult<CollectionDefaults, unknown>;
  abstract readonly options: Capabilities;
  /** The choices themselves, edited in place. */
  abstract readonly current: CollectionDefaults;
  /** The chosen libraries, by Overture's ID. */
  abstract readonly libraryIds: string[];
  /** What the chosen libraries hold, movies first. */
  abstract readonly mediaTypes: MediaType[];
  /** Plex evaluates the criteria, instead of Overture on each sync. */
  abstract smart: boolean;
  /** Every library the form can choose from. */
  protected abstract readonly libraries: () => LibrarySectionRead[];

  /** What the libraries of every media type it spans can do. */
  get capabilities() {
    return this.options.shared(this.mediaTypes);
  }
  get orders() {
    return availableOrders(this.capabilities, this.smart);
  }
  /** Whether it has what only Plex offers: smart collections, visibility and member labels. */
  get plex() {
    return onPlex(this.capabilities);
  }
  /** Whether some of its libraries are off Plex, where its collections stay regular. */
  get mixedServers() {
    return !!this.capabilities?.server_types.some((server) => server !== "plex");
  }
  /** What takes requests and tags for the media it covers. */
  get arr() {
    return arrNames(this.mediaTypes);
  }

  /** Make its collections smart or regular, dropping an order the new kind cannot keep. */
  switchKind(smart: boolean) {
    this.smart = smart;
    this.dropUnoffered();
  }

  /**
   * Clears what the form no longer offers: smart without a Plex library, then
   * an order its kind and libraries cannot keep.
   */
  dropUnoffered() {
    if (this.smart && !spansPlex(this.libraries(), this.libraryIds)) this.smart = false;
    const { order_type: order } = this.current;
    if (order && !this.orders.includes(order)) this.current.order_type = null;
  }
}

/** The form of one collection, which holds its rule. */
export abstract class CollectionRuleForm extends PolicyForm {
  abstract rule: EditedRule;
  abstract title: string;
  abstract collectionGroup: string;
  abstract tmdbCollectionId: number | null;
  /** The saved collection it edits, or null for a new one. */
  abstract readonly collectionId: number | null;
  /** Criteria of a library just left, so swapping one for another keeps them. */
  protected readonly lastCriteria = new SvelteMap<MediaType, FilterGroupOutput>();
  abstract typeOf(libraryId: string): MediaType;

  /** Its group's defaults and its libraries' capabilities; made last, as they read the form at once. */
  protected formQueries() {
    return {
      defaults: createQuery(() =>
        getCollectionDefaultsOptions({ query: { name: this.collectionGroup || undefined } }),
      ),
      options: new Capabilities(() =>
        this.libraryIds.map((id) => ({ id, media_type: this.typeOf(id) })),
      ),
    };
  }

  get current() {
    return this.rule;
  }
  get smart() {
    return this.rule.smart;
  }
  set smart(smart: boolean) {
    this.rule.smart = smart;
  }
  get libraryIds() {
    return this.rule.libraries.map((entry) => entry.library_id);
  }
  get mediaTypes(): MediaType[] {
    const held = new SvelteSet(this.libraryIds.map((id) => this.typeOf(id)));
    return MEDIA_TYPES.filter((mediaType) => held.has(mediaType));
  }
  /** What the criteria of one of its libraries can test. */
  targetOf(libraryId: string): CriteriaTarget {
    const mediaType = this.typeOf(libraryId);
    const capabilities = this.options.forLibrary(libraryId, mediaType);
    const library = this.libraries().find((each) => each.id === libraryId);
    return {
      fields: availableFields(capabilities, this.smart),
      sources: capabilities?.sources ?? [],
      mediaType,
      libraryId,
      scope: library ? libraryScope(library) : libraryId,
    };
  }

  /** What saving sends: what names the collection, and its rule. */
  protected body() {
    return {
      title: this.title.trim(),
      collection_group: this.collectionGroup.trim(),
      tmdb_collection_id: this.tmdbCollectionId,
      rule: $state.snapshot(this.rule),
    } satisfies CollectionWrite;
  }

  /** Add a library to the rule, or take it out. */
  protected chooseLibrary(libraryId: string, chosen: boolean, fallback: FilterGroupOutput) {
    const mediaType = this.typeOf(libraryId);
    const leaving = this.rule.libraries.find((entry) => entry.library_id === libraryId);
    if (chosen === !!leaving) return;
    if (leaving) this.lastCriteria.set(mediaType, $state.snapshot(leaving.criteria));
    this.rule.libraries = chosen
      ? [
          ...this.rule.libraries,
          { library_id: libraryId, criteria: this.startingCriteria(mediaType) ?? fallback },
        ]
      : this.rule.libraries.filter((entry) => entry.library_id !== libraryId);
    this.dropUnoffered();
  }

  /** The criteria a library starts with: another's of its kind, or the last one's. */
  private startingCriteria(mediaType: MediaType) {
    const alike = this.rule.libraries.find((entry) => this.typeOf(entry.library_id) === mediaType);
    return alike
      ? structuredClone($state.snapshot(alike.criteria))
      : this.lastCriteria.get(mediaType);
  }
}

/** A generator split by *dimension*, starting with what the dimension starts sets with. */
export function withDimension(
  generator: CollectionGeneratorOutput,
  dimension: CollectionDimensionRead,
  mediaTypes: readonly MediaType[],
): CollectionGeneratorOutput {
  return {
    ...generator,
    dimension: dimension.dimension,
    title_format: dimension.title_format,
    strip_prefix: dimension.strip_prefix,
    strip_suffix: dimension.strip_suffix,
    custom_values:
      dimension.dimension === "custom"
        ? generator.custom_values.length > 0
          ? generator.custom_values
          : [customValue(mediaTypes)]
        : [],
  };
}

/** A custom set's new value, making collections of each of *mediaTypes*. */
export function customValue(mediaTypes: readonly MediaType[]): CustomSetValueOutput {
  return {
    name: "",
    criteria: Object.fromEntries(mediaTypes.map((mediaType) => [mediaType, emptyGroup()])),
  };
}
