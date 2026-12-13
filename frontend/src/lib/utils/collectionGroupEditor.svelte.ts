import { createMutation, createQuery } from "@tanstack/svelte-query";
import {
  bulkOperateCollectionsMutation,
  getCollectionGroupPolicyOptions,
  listCollectionGroupsOptions,
  listCollectionsOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type { CollectionRead, LibrarySectionRead } from "../../generated/rest/types.gen";
import { queryClient } from "../rest/queryClient";
import { goToCollectionsList, goToGroup } from "../router/routes";
import { confirmAction, createNotifier } from "../stores/notificationState.svelte";
import { CollectionExport } from "./collectionExport.svelte";
import { CollectionGroupForm } from "./collectionGroupForm.svelte";
import { CollectionGroupActions } from "./collectionGroups.svelte";
import { runBulkCollections } from "./bulkCollections";
import { errorMessage } from "./errors";
import { countOf } from "./plural";
import { openSync } from "./syncShortcut";

/** A group's page: its defaults, its set, its collections, and what can be done to it. */
export class CollectionGroupEditor {
  readonly creating = false;
  readonly form: CollectionGroupForm;
  readonly actions: CollectionGroupActions;
  readonly exporter = new CollectionExport();
  /** The saved group, which the form starts from. */
  readonly saved;
  private readonly collections = createQuery(() => listCollectionsOptions());
  private readonly groups = createQuery(() => listCollectionGroupsOptions());
  private readonly assign = createMutation(() => bulkOperateCollectionsMutation());
  private readonly feedback = createNotifier();

  private readonly group: () => string;

  constructor(group: () => string, libraries: () => LibrarySectionRead[]) {
    this.group = group;
    this.saved = createQuery(() => getCollectionGroupPolicyOptions({ path: { name: group() } }));
    this.form = new CollectionGroupForm(
      libraries,
      () => this.members.flatMap((row) => row.media_types),
      () => this.saved.data,
    );
    this.actions = new CollectionGroupActions(
      group,
      () => (this.groups.data ?? []).map((each) => each.name).filter((name) => name !== this.name),
      () => (this.collections.data ? this.members.length : null),
    );
  }

  get name() {
    return this.group();
  }
  /** The collections Overture manages in the group, its separator aside. */
  get members(): CollectionRead[] {
    return (this.collections.data ?? []).filter(
      (row) => row.managed && row.kind !== "separator" && row.collection_group === this.name,
    );
  }
  /**
   * The collections Overture manages in other groups, which can join this one.
   * A set's collections stay in its group, since the set would make them again.
   */
  get candidates(): CollectionRead[] {
    return (this.collections.data ?? []).filter(
      (row) =>
        row.managed &&
        row.kind !== "separator" &&
        row.generated_value === null &&
        row.collection_group !== this.name,
    );
  }
  get defaults() {
    return this.form.defaults;
  }
  get capabilities() {
    return this.form.options.for(this.form.mediaTypes[0] ?? "movie");
  }
  get busy() {
    return this.form.busy || this.actions.busy || this.exporter.busy || this.assign.isPending;
  }
  /** Nothing keeps a group from being saved. */
  readonly blocker = null;

  /**
   * Move the collections *ids* into this group, each saved at once.
   *
   * @returns The ids that failed to move, to try again.
   */
  async addMembers(ids: readonly number[]) {
    const name = this.name;
    const titles = Object.fromEntries(this.candidates.map((row) => [row.id, row.title]));
    try {
      const result = await runBulkCollections(
        { collection_ids: [...ids], operation: "set_group", collection_group: name },
        async (body) => this.assign.mutateAsync({ body }),
      );
      if (result.collection_ids.length > 0) {
        this.feedback.success(
          `Added ${countOf(result.collection_ids.length, "collection")} to "${name}". They get its settings with their next sync.`,
        );
      }
      for (const [id, error] of Object.entries(result.errors)) {
        this.feedback.error(`${titles[id] ?? id}: ${error}`);
      }
      return Object.keys(result.errors).map(Number);
    } catch (error) {
      this.feedback.error(errorMessage(error, "Could not add the collections"));
      return [...ids];
    }
  }

  /** Start the form over from the saved group, as after a change saved elsewhere. */
  async reload() {
    this.form.reset(
      await queryClient.query({
        ...getCollectionGroupPolicyOptions({ path: { name: this.name } }),
        staleTime: 0,
      }),
    );
  }

  /** Save in Overture; with `sync`, then open Sync with only this group chosen. */
  async save(sync = false) {
    const name = this.name;
    if (!(await this.form.save(name))) return false;
    if (sync) await openSync({ groups: [name] });
    else this.feedback.success(`Saved "${name}". Its collections get it with their next sync.`);
    return true;
  }

  /**
   * Remove the group's set, saving at once; the collections it made stay in
   * the group as ordinary collections, editable and deletable on their own.
   */
  async stopSet() {
    const name = this.name;
    const confirmed = await confirmAction({
      title: `Stop the set of "${name}"?`,
      message:
        "It stops making and updating collections. The ones it made stay in the group as ordinary collections you can edit or delete. Other unsaved changes on this page are saved with it.",
      confirmLabel: "Stop the set",
    });
    if (!confirmed) return;
    const generator = this.form.generator;
    this.form.generator = null;
    if (await this.form.save(name)) {
      this.feedback.success(`"${name}" no longer makes collections.`);
    } else {
      this.form.generator = generator;
    }
  }

  async rename() {
    const name = await this.actions.rename();
    if (name) goToGroup(name);
  }

  async delete() {
    if (await this.actions.delete()) goToCollectionsList();
  }

  /** Download the group, its set and the collections it holds as a portable file. */
  async export() {
    return this.exporter.run({ groups: [this.name] }, this.name);
  }
}
