import { createMutation, createQuery } from "@tanstack/svelte-query";
import {
  getCollectionDefaultsOptions,
  getCollectionGroupPolicyOptions,
  getCollectionGroupPolicyQueryKey,
  saveCollectionGroupPolicyMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CollectionDimensionRead,
  CollectionGroupPolicyOutput,
  LibrarySectionRead,
  MediaType,
} from "../../../generated/rest/types.gen";
import { queryClient } from "../../rest/queryClient";
import { createNotifier } from "../../stores/notificationState.svelte";
import { availableOrders } from "../../utils/collections/collectionCriteria";
import {
  ARR_NAMES,
  withDimension,
  type SetGenerator,
  type SetPolicy,
} from "./collectionFormShared.svelte";
import { draftOf } from "../../utils/draft.svelte";
import { errorMessage } from "../../utils/errors";
import { CollectionOptions as Capabilities, spansPlex } from "../libraries.svelte";
import { toggleSelectedValue } from "../../utils/popupSelection";
import { MEDIA_TYPES } from "../../../generated/settings";

/** A group's defaults, and the set it runs when it is one. */
export type GroupDraft = SetPolicy & { generator: SetGenerator | null };

/**
 * What a group page edits and a new set saves: the group's defaults, which
 * its collections inherit, and for a set what it creates them from.
 */
export class CollectionGroupForm {
  /** The global defaults a group's choice left at Default falls back to. */
  readonly defaults = createQuery(() => getCollectionDefaultsOptions());
  readonly options: Capabilities;
  private readonly request = createMutation(() => saveCollectionGroupPolicyMutation());
  private readonly feedback = createNotifier();
  readonly #draft;

  private readonly libraries: () => LibrarySectionRead[];
  /** The media types a group's collections hold; a set's come from its libraries. */
  private readonly heldTypes: () => MediaType[];

  constructor(
    libraries: () => LibrarySectionRead[],
    heldTypes: () => MediaType[],
    /** The saved group, taken once it loads; a new set starts empty. */
    saved: () => CollectionGroupPolicyOutput | null | undefined = () => null,
  ) {
    this.libraries = libraries;
    this.heldTypes = heldTypes;
    this.#draft = draftOf<GroupDraft>(saved, { generator: null });
    this.options = new Capabilities(() => this.chosenLibraries);
  }

  get current(): GroupDraft {
    return this.#draft.current;
  }
  /** Start over from *draft*, as a preset fills the form. */
  reset(draft: GroupDraft) {
    this.#draft.current = draft;
  }
  get generator(): SetGenerator | null {
    return this.current.generator;
  }
  set generator(generator: SetGenerator | null) {
    this.current.generator = generator;
  }
  get busy() {
    return this.request.isPending;
  }
  /** The libraries the set spans; a group without one spans none. */
  get libraryIds(): string[] {
    return this.generator?.library_ids ?? [];
  }
  /** The set's libraries that are still configured. */
  private get chosenLibraries(): LibrarySectionRead[] {
    return this.libraries().filter((library) => this.libraryIds.includes(library.id));
  }
  /** What the set's libraries hold, or the group's collections; an empty group either. */
  get mediaTypes(): MediaType[] {
    const held = this.generator
      ? this.chosenLibraries.map((library) => library.media_type)
      : this.heldTypes();
    const types = MEDIA_TYPES.filter((type) => held.includes(type));
    return types.length > 0 ? types : [...MEDIA_TYPES];
  }
  /** What every library it covers can do. */
  get capabilities() {
    return this.options.shared(this.mediaTypes);
  }
  get dimensions(): CollectionDimensionRead[] {
    return this.capabilities?.dimensions ?? [];
  }
  get orders() {
    return availableOrders(this.capabilities, !!this.generator?.smart);
  }
  /** What takes requests and tags for the media it covers. */
  get arr() {
    return this.capabilities?.arr
      ? this.mediaTypes.map((type) => ARR_NAMES[type]).join(" and ")
      : null;
  }

  /** Make the set's collections smart or regular, dropping an order the new kind cannot keep. */
  switchKind(smart: boolean) {
    if (!this.generator) return;
    this.generator.smart = smart;
    this.dropUnoffered();
  }

  setLibrary(id: string, chosen: boolean) {
    const generator = this.generator;
    if (!generator || generator.library_ids.includes(id) === chosen) return;
    generator.library_ids = toggleSelectedValue(generator.library_ids, id);
    this.dropUnoffered();
  }

  /**
   * Clears what the form no longer offers, as a collection's form does: smart
   * without a Plex library, a custom value's criteria for a media type the
   * set's libraries do not hold, then an order the set's kind cannot keep.
   */
  dropUnoffered() {
    const generator = this.generator;
    if (generator?.smart && !spansPlex(this.libraries(), generator.library_ids)) {
      generator.smart = false;
    }
    const values = generator?.custom_values ?? [];
    for (const value of values) {
      if (!this.mediaTypes.includes("movie")) delete value.criteria.movie;
      if (!this.mediaTypes.includes("show")) delete value.criteria.show;
    }
    const order = this.current.order_type;
    if (order != null && !this.orders.includes(order)) this.current.order_type = null;
  }

  /** Split the set by *dimension*, starting it and its collections with the dimension's defaults. */
  chooseDimension(dimension: CollectionDimensionRead) {
    const generator = this.generator;
    if (!generator) return;
    this.generator = withDimension(generator, dimension, this.mediaTypes);
    this.current.order_type = dimension.order_type;
  }

  /**
   * Save the group as *name*, throwing why it could not be.
   *
   * A *newSet* never replaces another set, and keeps the defaults an existing
   * group of that name already has wherever the form leaves one at Default.
   */
  async submit(name: string, newSet = false): Promise<void> {
    const path = { name };
    let body = $state.snapshot(this.current);
    if (newSet) {
      const existing = await queryClient.query(getCollectionGroupPolicyOptions({ path }));
      const chosen = Object.fromEntries(Object.entries(body).filter(([, value]) => value !== null));
      body = { ...existing, ...chosen, generator: body.generator };
    }
    const saved = await this.request.mutateAsync({ path, query: { new_set: newSet }, body });
    queryClient.setQueryData(getCollectionGroupPolicyQueryKey({ path }), saved);
    // What was saved becomes what unsaved edits are compared with.
    this.reset(saved);
  }

  /** Save an existing group as *name*, saying why it could not be. */
  async save(name: string): Promise<boolean> {
    if (this.busy) return false;
    try {
      await this.submit(name);
      return true;
    } catch (error) {
      this.feedback.error(errorMessage(error, `Could not save "${name}"`));
      return false;
    }
  }
}
