import { createQuery } from "@tanstack/svelte-query";
import { getCollectionDefaultsOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import type { SvelteMap } from "svelte/reactivity";
import { SvelteSet } from "svelte/reactivity";
import type {
  ArtStyle,
  AutoArtSource,
  CollectionCreate,
  CollectionDimensionRead,
  CollectionFiltering,
  CollectionGeneratorOutput,
  CollectionGroupPolicyInput,
  CollectionMode,
  CollectionOrder,
  CollectionPosterStyle,
  CollectionRuleWriteOutput,
  CustomSetValueOutput,
  FilterGroupOutput,
  LibrarySectionRead,
  MediaType,
  SyncMode,
} from "../../../generated/rest/types.gen";
import {
  availableFields,
  availableOrders,
  emptyGroup,
} from "../../utils/collections/collectionCriteria";
import { CollectionOptions as Capabilities, spansPlex } from "../libraries.svelte";
import { MEDIA_TYPES } from "../../../generated/settings";

/** What takes requests and tags for each media type's titles. */
export const ARR_NAMES = { movie: "Radarr", show: "Sonarr" } as const satisfies Record<
  MediaType,
  string
>;

/** Collection policy as a collection, a group and the global defaults hold it. */
export type PolicyData = {
  sync_mode?: SyncMode | null;
  minimum_items?: number | null;
  delete_below_minimum?: boolean | null;
  auto_art?: AutoArtSource[] | null;
  generated_style?: ArtStyle | null;
  generated_title_only?: boolean | null;
  overturedb_posters?: CollectionPosterStyle[] | null;
  backgrounds?: boolean | null;
  themes?: boolean | null;
  auto_match_theme?: boolean | null;
  request_missing?: boolean | null;
  member_label?: string | null;
  arr_tag?: string | null;
  collection_filtering?: CollectionFiltering | null;
  collection_mode?: CollectionMode | null;
  order_type?: CollectionOrder | null;
  visible_home?: boolean | null;
  visible_shared?: boolean | null;
  visible_library?: boolean | null;
  home_order?: number | null;
  sort_title_format?: string | null;
  summary_format?: string | null;
};

/** When collections are active each year, at any level; syncs follow Sync schedules. */
export type ScheduleData = {
  active_start_mmdd?: string | null;
  active_end_mmdd?: string | null;
  delete_when_inactive?: boolean | null;
};

/** What a new collection form creates. */
export type DraftKind = "collection" | "set";

/** A set's generator, whose criteria the form always edits in place. */
export type SetGenerator = CollectionGeneratorOutput & { criteria: FilterGroupOutput };
/** The defaults a set's group gives its collections. */
export type SetPolicy = Omit<CollectionGroupPolicyInput, "generator">;

/** Fields and helpers shared between mounted collection editors and unsaved drafts. */
export type CollectionFormLike = {
  readonly mediaTypes: MediaType[];
  readonly options: Capabilities;
  readonly capabilities: ReturnType<Capabilities["for"]>;
  readonly lastCriteria: SvelteMap<MediaType, FilterGroupOutput>;
  readonly orders: CollectionOrder[];
  rule: CollectionRuleWriteOutput;
  title: string;
  collectionGroup: string;
  tmdbCollectionId: number | undefined;
  /** A chosen library is on Plex, so the collection can be smart. */
  readonly spansPlex: boolean;
  typeOf: (libraryId: string) => MediaType;
};

/** Make the criteria Plex's live filter or Overture's, dropping an order the new kind cannot keep. */
export function switchKind(form: CollectionFormLike, smart: boolean) {
  form.rule.smart = smart;
  dropUnoffered(form);
}

/**
 * Clears what the form no longer offers: smart without a Plex library, then
 * an order the collection's kind and libraries cannot keep.
 */
export function dropUnoffered(form: CollectionFormLike) {
  if (form.rule.smart && !form.spansPlex) form.rule.smart = false;
  const { order_type: order } = form.rule;
  if (order && !form.orders.includes(order)) form.rule.order_type = null;
}

/** What a collection form derives from its rule and the libraries it names. */
export abstract class CollectionRuleForm {
  abstract rule: CollectionRuleWriteOutput;
  abstract collectionGroup: string;
  abstract readonly options: Capabilities;
  abstract typeOf(libraryId: string): MediaType;
  /** Every library the form can choose from. */
  protected abstract readonly libraries: () => LibrarySectionRead[];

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

  get smart() {
    return this.rule.smart;
  }
  get spansPlex() {
    return spansPlex(this.libraries(), this.libraryIds);
  }
  get libraryIds() {
    return this.rule.libraries.map((entry) => entry.library_id);
  }
  /** What the chosen libraries hold, movies first. */
  get mediaTypes(): MediaType[] {
    return heldTypes(this.libraryIds, (id) => this.typeOf(id));
  }
  get capabilities() {
    return this.options.for(this.mediaTypes[0] ?? "movie");
  }
  /** What takes requests and tags for the chosen libraries. */
  get arr() {
    const usable = this.mediaTypes.filter((mediaType) => this.options.for(mediaType).data?.arr);
    return usable.map((mediaType) => ARR_NAMES[mediaType]).join(" and ") || null;
  }
  fieldsFor(libraryId: string) {
    return availableFields(this.options.forLibrary(libraryId, this.typeOf(libraryId)), this.smart);
  }
  get orders() {
    return availableOrders(this.options.shared(this.mediaTypes), this.smart);
  }
}

export function defaultRule(): CollectionRuleWriteOutput {
  return {
    libraries: [],
    smart: false,
    limit: null,
    sync_mode: null,
    minimum_items: null,
    delete_below_minimum: null,
    sort_title_format: null,
    summary_format: null,
    auto_art: null,
    generated_style: null,
    generated_title_only: null,
    overturedb_posters: null,
    backgrounds: null,
    themes: null,
    auto_match_theme: null,
    collection_mode: null,
    collection_filtering: null,
    visible_home: null,
    visible_shared: null,
    visible_library: null,
    order_type: null,
    active_start_mmdd: null,
    active_end_mmdd: null,
    delete_when_inactive: null,
    request_missing: null,
    member_label: null,
    arr_tag: null,
    home_order: null,
  };
}

/** A generator split by *dimension*, starting with what the dimension starts sets with. */
export function withDimension(
  generator: SetGenerator,
  dimension: CollectionDimensionRead,
  mediaTypes: readonly MediaType[],
): SetGenerator {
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

export function defaultGenerator(libraryIds: string[] = []): SetGenerator {
  return {
    dimension: "decade",
    library_ids: libraryIds,
    include: [],
    exclude: [],
    top: null,
    title_format: "{value}s",
    strip_prefix: "",
    strip_suffix: "",
    criteria: emptyGroup(),
    smart: false,
    custom_values: [],
    aliases: [],
  };
}

/** Radarr, Sonarr or both, as far as the form's libraries can use them. */
function heldTypes(libraryIds: string[], typeOf: (id: string) => MediaType): MediaType[] {
  const held = new SvelteSet(libraryIds.map(typeOf));
  return MEDIA_TYPES.filter((mediaType) => held.has(mediaType));
}

/** What a collection form saves: what names the collection, and its rule. */
export function collectionBody(form: CollectionFormLike): CollectionCreate {
  return {
    title: form.title.trim(),
    collection_group: form.collectionGroup.trim(),
    tmdb_collection_id: form.tmdbCollectionId ?? null,
    rule: $state.snapshot(form.rule),
  };
}

/** The criteria a library starts with: another of its kind's, the last one's, or none. */
function startingCriteria(
  form: CollectionFormLike,
  mediaType: MediaType,
  fallback: FilterGroupOutput,
): FilterGroupOutput {
  const alike = form.rule.libraries.find((entry) => form.typeOf(entry.library_id) === mediaType);
  return alike
    ? structuredClone($state.snapshot(alike.criteria))
    : (form.lastCriteria.get(mediaType) ?? fallback);
}

/** Add a library to the form's rule, or take it out. */
export function setLibrary(
  form: CollectionFormLike,
  libraryId: string,
  chosen: boolean,
  fallback: FilterGroupOutput,
) {
  const leaving = form.rule.libraries.find((entry) => entry.library_id === libraryId);
  if (leaving) form.lastCriteria.set(form.typeOf(libraryId), $state.snapshot(leaving.criteria));
  form.rule.libraries = chosen
    ? [
        ...form.rule.libraries,
        {
          library_id: libraryId,
          criteria: startingCriteria(form, form.typeOf(libraryId), fallback),
        },
      ]
    : form.rule.libraries.filter((entry) => entry.library_id !== libraryId);
  dropUnoffered(form);
}
