import { createMutation, createQuery } from "@tanstack/svelte-query";
import {
  bulkOperateCollectionsMutation,
  deleteCollectionGroupMutation,
  getCollectionGroupPolicyOptions,
  listCollectionGroupsOptions,
  listCollectionsOptions,
  renameCollectionGroupMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CollectionGroupDelete,
  CollectionRead,
  LibrarySectionRead,
} from "../../../generated/rest/types.gen";
import { queryClient } from "../../rest/queryClient";
import { goToCollectionsList, goToGroup } from "../../router/routes";
import { chooseAction, confirmAction, createNotifier } from "../../stores/notificationState.svelte";
import { settingsState } from "../../stores/settingsState.svelte";
import { syncSelection } from "../../stores/syncSelection.svelte";
import { errorMessage } from "../../utils/errors";
import { renameAssetsGroup } from "../operations/assetsForm.svelte";
import { CollectionExport } from "./collectionExport.svelte";
import { CollectionGroupForm } from "./collectionGroupForm.svelte";
import { describeFailures, reportOutcome, runBulkCollections } from "../bulkOperations";
import { countOf } from "../../utils/plural";
import { openSync } from "./syncShortcut";

/** A group's page: its defaults, its set, its collections, and what can be done to it. */
export class CollectionGroupEditor {
  readonly form: CollectionGroupForm;
  /** The name it is renamed to, starting as its own. */
  newName = $derived.by(() => this.name);
  readonly exporter = new CollectionExport();
  /** The saved group, which the form starts from. */
  readonly saved;
  private readonly collections = createQuery(() => listCollectionsOptions());
  private readonly groups = createQuery(() => listCollectionGroupsOptions());
  private readonly renameRequest = createMutation(() => renameCollectionGroupMutation());
  private readonly deleteRequest = createMutation(() => deleteCollectionGroupMutation());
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
  get busy() {
    return (
      this.form.busy ||
      this.renameRequest.isPending ||
      this.deleteRequest.isPending ||
      this.exporter.busy ||
      this.assign.isPending
    );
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
    let failed = [...ids];
    await reportOutcome(
      this.feedback,
      this.candidates,
      "Could not add the collections",
      async () => {
        const result = await runBulkCollections(
          { collection_ids: [...ids], operation: "set_group", collection_group: name },
          async (body) => this.assign.mutateAsync({ body }),
        );
        failed = Object.keys(result.errors).map(Number);
        return {
          done: `Added ${countOf(result.collection_ids.length, "collection")} to "${name}". They get its settings with their next sync.`,
          errors: result.errors,
        };
      },
    );
    return failed;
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
    const name = this.newName.trim();
    if (
      !(await this.feedback.attempt("Could not rename group", async () =>
        this.renameRequest.mutateAsync({ path: { name: this.name }, body: { name } }),
      ))
    ) {
      return;
    }
    syncSelection.renameGroup(this.name, name);
    renameAssetsGroup(this.name, name);
    this.feedback.success("Group renamed.");
    goToGroup(name);
  }

  /** Ask what happens to its collections, if it has any, then delete the group. */
  async delete() {
    // Until its collections are known, it may hold some.
    const empty = this.collections.data !== undefined && this.members.length === 0;
    const body = empty ? await this.confirmEmpty() : await this.chooseScope();
    if (!body) return;
    try {
      const result = await this.deleteRequest.mutateAsync({ path: { name: this.name }, body });
      const failed = Object.keys(result.errors).length;
      if (failed > 0) {
        this.feedback.error(
          `The group was kept, as ${countOf(failed, "collection")} failed: ${describeFailures(result.errors, this.members)}`,
        );
        return;
      }
    } catch (error) {
      this.feedback.error(errorMessage(error, "Could not delete group"));
      return;
    }
    this.feedback.success("Group deleted.");
    goToCollectionsList();
  }

  /** An empty group has no collections to decide about. */
  private async confirmEmpty(): Promise<CollectionGroupDelete | null> {
    const confirmed = await confirmAction({
      title: `Delete group "${this.name}"?`,
      message: "It holds no collections; only its defaults are removed.",
      confirmLabel: "Delete group",
      destructive: true,
    });
    return confirmed ? {} : null;
  }

  private async chooseScope(): Promise<CollectionGroupDelete | null> {
    const others = (this.groups.data ?? []).filter((group) => group.name !== this.name);
    const options: { body: CollectionGroupDelete; label: string; description?: string }[] = [
      ...others.map(({ name }) => ({
        body: { collections: "move" as const, group: name },
        label: `Move them to ${name}`,
      })),
      {
        body: { collections: "orphan" },
        label: "Orphan them",
        description: "Overture stops managing them; the server keeps them, listed under Unmanaged.",
      },
      {
        body: { collections: "both" },
        label: `Remove them from Overture and ${settingsState.media_server_name}`,
      },
    ];
    const chosen = await chooseAction({
      title: `Delete group "${this.name}"?`,
      message: "Choose what happens to its collections. Media files are always kept.",
      confirmLabel: "Delete group",
      destructive: true,
      choices: options.map(({ label, description }, index) => ({
        value: String(index),
        label,
        description,
      })),
    });
    return options.find((_, index) => String(index) === chosen)?.body ?? null;
  }

  /** Download the group, its set and the collections it holds as a portable file. */
  async export() {
    return this.exporter.run({ groups: [this.name] }, this.name);
  }
}
