import { createMutation } from "@tanstack/svelte-query";
import {
  deleteCollectionMutation,
  getCollectionOptions,
  orphanCollectionMutation,
  setCollectionMembersMutation,
  updateCollectionMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type {
  CollectionDetail,
  CollectionOrder,
  CollectionRead,
  DeleteCollectionData,
  LibrarySectionRead,
  MediaType,
} from "../../../generated/rest/types.gen";
import { storeCollectionDetail } from "../../rest/cache";
import { queryClient } from "../../rest/queryClient";
import { closeCollection } from "../../router/routes";
import { chooseAction, confirmAction, createNotifier } from "../../stores/notificationState.svelte";
import { settingsState } from "../../stores/settingsState.svelte";
import { emptyGroup } from "../../utils/collections/collectionCriteria";
import { CollectionRuleForm, type EditedRule } from "./collectionFormShared.svelte";
import { draftOf } from "../../utils/draft.svelte";
import { DEFAULT_COLLECTION_RULE } from "../../../generated/settings";
import type { CollectionOptions as Capabilities } from "../libraries.svelte";
import { openSync } from "./syncShortcut";

/** The part of a saved collection's rule its form edits. */
function editableRule(saved: CollectionDetail | null): EditedRule | null {
  if (!saved?.rule) return null;
  const {
    last_error: _error,
    last_synced_at: _synced,
    source_summary: _summary,
    ...editable
  } = saved.rule;
  return editable;
}

/** Form drafts and actions for one mounted collection. */
export class CollectionEditor extends CollectionRuleForm {
  readonly defaults;
  readonly options: Capabilities;
  // Drafts reset when saved fields change, not when unrelated collection data changes.
  private readonly savedTitle = $derived.by(() => this.row().title);
  title = $derived(this.savedTitle);
  private readonly savedGroup = $derived.by(() => this.row().collection_group);
  // Only a collection Overture manages has an editor, and every one names a group.
  collectionGroup = $derived(this.savedGroup ?? "");
  private readonly savedTmdbId = $derived.by(() => this.row().tmdb_collection_id);
  tmdbCollectionId = $derived(this.savedTmdbId);
  /** The saved rule's editable part, taken once its details load. */
  readonly #rule = draftOf(() => editableRule(this.saved()), DEFAULT_COLLECTION_RULE);
  get rule() {
    return this.#rule.current;
  }
  set rule(rule: EditedRule) {
    this.#rule.current = rule;
  }

  private readonly updateRequest = createMutation(() => updateCollectionMutation());
  private readonly membersRequest = createMutation(() => setCollectionMembersMutation());
  private readonly deleteRequest = createMutation(() => deleteCollectionMutation());
  private readonly orphanRequest = createMutation(() => orphanCollectionMutation());
  private readonly feedback = createNotifier();

  private readonly row: () => CollectionRead;
  /** Its rule and members, null while they load. */
  private readonly saved: () => CollectionDetail | null;
  protected readonly libraries: () => LibrarySectionRead[];

  /** Edits a collection Overture manages; an unmanaged one is only adopted. */
  constructor(
    row: () => CollectionRead,
    saved: () => CollectionDetail | null,
    libraries: () => LibrarySectionRead[],
  ) {
    super();
    this.row = row;
    this.saved = saved;
    this.libraries = libraries;
    const queries = this.formQueries();
    this.defaults = queries.defaults;
    this.options = queries.options;
  }

  get collection() {
    return this.row();
  }

  /** Its members in their order; none are known while its details load. */
  get memberIds(): number[] {
    return this.saved()?.member_ids ?? [];
  }
  typeOf(libraryId: string): MediaType {
    return (
      this.libraries().find((library) => library.id === libraryId)?.media_type ??
      this.collection.media_types[0] ??
      "movie"
    );
  }
  setLibrary(libraryId: string, chosen: boolean) {
    this.chooseLibrary(libraryId, chosen, emptyGroup());
  }
  /** Its collection set decides the criteria and title of a generated collection. */
  get generated() {
    return this.collection.generated_value !== null;
  }
  /** Append keeps members a sync no longer matches, so members can be added by hand too. */
  get manualMembersAllowed() {
    return this.collection.kind !== "smart" && this.saved()?.effective_sync_mode === "append";
  }

  /** Why the form cannot be saved yet, or null when it can. */
  get blocker(): string | null {
    if (!this.title.trim()) return "Enter a title";
    if (!this.collectionGroup.trim()) return "Choose a group";
    return null;
  }

  get busy() {
    return (
      this.updateRequest.isPending ||
      this.membersRequest.isPending ||
      this.deleteRequest.isPending ||
      this.orphanRequest.isPending
    );
  }

  /** The saved collection this edits. */
  get collectionId(): number {
    return this.row().id;
  }

  private get target() {
    return { path: { collection_id: this.collectionId } };
  }

  private async perform(action: () => Promise<void>): Promise<boolean> {
    return this.busy ? false : this.feedback.attempt("Could not update the collection", action);
  }

  /** Start the form over from the saved collection, as after a change saved elsewhere. */
  async reload() {
    const saved = await queryClient.query({
      ...getCollectionOptions(this.target),
      staleTime: 0,
    });
    storeCollectionDetail(saved);
    const rule = editableRule(saved);
    if (rule) this.rule = rule;
  }

  /** Save in Overture; with `sync`, then open Sync with only this collection chosen. */
  async save(sync = false) {
    const body = this.body();
    return this.perform(async () => {
      const saved = await this.updateRequest.mutateAsync({ ...this.target, body });
      storeCollectionDetail(saved);
      if (sync) await openSync({ collectionIds: [saved.id] });
      else this.feedback.success("Saved. Its next sync sends the changes to the server.");
    });
  }

  async setMembers(memberIds: number[], order: CollectionOrder = this.collection.order_type) {
    return this.perform(async () => {
      storeCollectionDetail(
        await this.membersRequest.mutateAsync({
          ...this.target,
          body: { member_ids: memberIds, order_type: order },
        }),
      );
    });
  }

  async removeMember(id: number) {
    return this.setMembers(this.memberIds.filter((member) => member !== id));
  }

  async addMember(id: number) {
    return this.setMembers([...this.memberIds, id]);
  }

  /** Put a member where *target*, another one, is. */
  async moveMember(id: number, target: number) {
    const ids = this.memberIds.filter((member) => member !== id);
    ids.splice(this.memberIds.indexOf(target), 0, id);
    return this.setMembers(ids, "custom");
  }

  /** Why the collection cannot be deleted: its set would make it again. */
  get deleteBlocker(): string | null {
    return this.generated ? "Its group's set made it; remove its value from the set" : null;
  }

  /** The servers holding a copy of it, or that a sync puts it on, as users know them. */
  get holders(): string {
    const held = this.collection.copies.filter((copy) => copy.server_item_id !== null);
    return held.length > 0
      ? settingsState.serverNames(held.map((copy) => copy.server_id))
      : settingsState.media_server_name;
  }

  /** Why Overture cannot stop managing it, or null when it can. */
  get orphanBlocker(): string | null {
    return this.collection.withheld
      ? `It is not on ${settingsState.media_server_name}; delete it instead`
      : this.deleteBlocker;
  }

  /** Stop managing it; the server keeps it, and it moves to Unmanaged. */
  async orphan() {
    if (
      this.orphanBlocker ||
      !(await confirmAction({
        title: "Orphan collection?",
        message: `Overture forgets the criteria, group and schedule of ${this.collection.title} and lists it under Unmanaged. ${this.holders} keeps it as it is; adopt it again to manage it.`,
        confirmLabel: "Orphan",
      }))
    ) {
      return;
    }
    // Storing the orphaned collection remounts the view that owns this editor.
    const { title } = this.collection;
    await this.perform(async () => {
      storeCollectionDetail(await this.orphanRequest.mutateAsync(this.target));
      this.feedback.success(`${title} is no longer managed by Overture.`);
    });
  }

  async delete() {
    if (this.deleteBlocker) return;
    const target = await chooseAction<
      NonNullable<NonNullable<DeleteCollectionData["query"]>["target"]>
    >({
      title: "Delete collection?",
      message: `Choose where to delete ${this.collection.title}. Media files are always kept.`,
      confirmLabel: "Delete",
      destructive: true,
      choices: [
        {
          value: "server",
          label: `From ${this.holders} only`,
          description:
            "Overture keeps its configuration, so a later manual or scheduled sync can recreate it.",
          unavailable: this.collection.withheld
            ? `It is not on ${settingsState.media_server_name}.`
            : undefined,
        },
        { value: "both", label: `From Overture and ${this.holders}` },
      ],
    });
    if (!target) return;
    await this.perform(async () => {
      await this.deleteRequest.mutateAsync({ ...this.target, query: { target } });
      if (target === "both") closeCollection();
    });
  }
}
