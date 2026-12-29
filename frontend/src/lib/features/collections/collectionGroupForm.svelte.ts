import { createMutation, createQuery } from "@tanstack/svelte-query";
import {
  getCollectionDefaultsOptions,
  getCollectionGroupPolicyQueryKey,
  saveCollectionGroupPolicyMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CollectionDimensionRead,
  CollectionGeneratorOutput,
  CollectionGroupPolicyOutput,
  LibrarySectionRead,
  MediaType,
} from "../../../generated/rest/types.gen";
import { queryClient } from "../../rest/queryClient";
import { createNotifier } from "../../stores/notificationState.svelte";
import { PolicyForm, withDimension } from "./collectionFormShared.svelte";
import { draftOf } from "../../utils/draft.svelte";
import { CollectionOptions as Capabilities } from "../libraries.svelte";
import { toggleSelectedValue } from "../../utils/popupSelection";
import { DEFAULT_GROUP_POLICY, MEDIA_TYPES } from "../../../generated/settings";

/**
 * What a group page edits and a new set saves: the group's defaults, which
 * its collections inherit, and for a set what it creates them from.
 */
export class CollectionGroupForm extends PolicyForm {
  /** The global defaults a group's choice left at Default falls back to. */
  readonly defaults = createQuery(() => getCollectionDefaultsOptions());
  readonly options: Capabilities;
  private readonly request = createMutation(() => saveCollectionGroupPolicyMutation());
  private readonly feedback = createNotifier();
  readonly #draft;

  protected readonly libraries: () => LibrarySectionRead[];
  /** The media types a group's collections hold; a set's come from its libraries. */
  private readonly heldTypes: () => MediaType[];

  constructor(
    libraries: () => LibrarySectionRead[],
    heldTypes: () => MediaType[],
    /** The saved group, taken once it loads; a new set starts empty. */
    saved: () => CollectionGroupPolicyOutput | null | undefined = () => null,
  ) {
    super();
    this.libraries = libraries;
    this.heldTypes = heldTypes;
    this.#draft = draftOf(saved, DEFAULT_GROUP_POLICY);
    this.options = new Capabilities(() => this.chosenLibraries);
  }

  get current(): CollectionGroupPolicyOutput {
    return this.#draft.current;
  }
  /** Start over from *draft*, as a preset fills the form. */
  reset(draft: CollectionGroupPolicyOutput) {
    this.#draft.current = draft;
  }
  get generator(): CollectionGeneratorOutput | null {
    return this.current.generator;
  }
  set generator(generator: CollectionGeneratorOutput | null) {
    this.current.generator = generator;
  }
  /** Plex evaluates the collections the set makes; a group without one makes none. */
  get smart() {
    return !!this.generator?.smart;
  }
  set smart(smart: boolean) {
    if (this.generator) this.generator.smart = smart;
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
  get dimensions(): CollectionDimensionRead[] {
    return this.capabilities?.dimensions ?? [];
  }

  setLibrary(id: string, chosen: boolean) {
    const generator = this.generator;
    if (!generator || generator.library_ids.includes(id) === chosen) return;
    generator.library_ids = toggleSelectedValue(generator.library_ids, id);
    this.dropUnoffered();
  }

  /** Clears a custom value's criteria for a media type its libraries do not hold, too. */
  override dropUnoffered() {
    super.dropUnoffered();
    const values = this.generator?.custom_values ?? [];
    for (const { criteria } of values) {
      if (!this.mediaTypes.includes("movie")) delete criteria.movie;
      if (!this.mediaTypes.includes("show")) delete criteria.show;
    }
  }

  /** Split the set by *dimension*, starting it and its collections with the dimension's defaults. */
  chooseDimension(dimension: CollectionDimensionRead) {
    const generator = this.generator;
    if (!generator) return;
    this.generator = withDimension(generator, dimension, this.mediaTypes);
    this.current.order_type = dimension.order_type;
  }

  /** Save the group as *name*, throwing why it could not be; a *newSet* never replaces another. */
  async submit(name: string, newSet = false): Promise<void> {
    const path = { name };
    const saved = await this.request.mutateAsync({
      path,
      query: { new_set: newSet },
      body: $state.snapshot(this.current),
    });
    queryClient.setQueryData(getCollectionGroupPolicyQueryKey({ path }), saved);
    // What was saved becomes what unsaved edits are compared with.
    this.reset(saved);
  }

  /** Save an existing group as *name*, saying why it could not be. */
  async save(name: string): Promise<boolean> {
    return this.busy
      ? false
      : this.feedback.attempt(`Could not save "${name}"`, async () => this.submit(name));
  }
}
