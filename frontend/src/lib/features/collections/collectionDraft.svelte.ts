import { parsedJson } from "../../utils/json";
import { isRecord } from "../../utils/guards";
import { createMutation, createQuery } from "@tanstack/svelte-query";
import {
  DEFAULT_COLLECTION_RULE,
  DEFAULT_GENERATOR,
  DIMENSION_LABELS,
  UNMANAGED_GROUP,
} from "../../../generated/settings";
import {
  createCollectionsMutation,
  listCollectionGroupsOptions,
  listCollectionPresetsOptions,
  listCollectionsOptions,
  readCollectionPresetFileMutation,
} from "../../../generated/rest/@tanstack/svelte-query.gen";
import type {
  AddedCollection,
  AdditionInput,
  AdditionOutput,
  CollectionDimensionRead,
  CollectionLibraryCriteriaOutput,
  CollectionPresetFile,
  LibrarySectionRead,
  MediaType,
  PresetListing,
  TmdbCollectionResponse,
} from "../../../generated/rest/types.gen";
import { forgetGroupPolicies } from "../../rest/cache";
import { goToCollection, goToCollectionsList, goToGroup } from "../../router/routes";
import { createNotifier } from "../../stores/notificationState.svelte";
import { reportOutcome } from "../bulkOperations";
import { emptyGroup, franchiseCriteria } from "../../utils/collections/collectionCriteria";
import { CollectionRuleForm, type DraftKind } from "./collectionFormShared.svelte";
import { CollectionGroupForm } from "./collectionGroupForm.svelte";
import { librarySummary, type CollectionOptions as Capabilities } from "../libraries.svelte";
import { countOf } from "../../utils/plural";
import { openSync } from "./syncShortcut";

/** Whether *value* can be a file Overture exports; the server checks what it holds. */
function isCollectionsFile(value: unknown): value is CollectionPresetFile {
  return isRecord(value);
}

/** What a set splits by, in a sentence. */
function dimensionLabel(dimension: keyof typeof DIMENSION_LABELS): string {
  return DIMENSION_LABELS[dimension].toLowerCase();
}

/** Something a new set's form found that the person should know before saving. */
type SetNotice = {
  tone: "error" | "warning" | "info";
  title: string;
  message: string;
  group?: string;
};

function sameName(a: string, b: string) {
  return a.trim().toLocaleLowerCase() === b.trim().toLocaleLowerCase();
}

/** A preset's or file's collection or set that this install can add. */
export type PresetChoice = {
  /** What names it across reloads of the gallery, which rebuild its objects. */
  key: string;
  listing: PresetListing;
  name: string;
  addition: AdditionOutput;
};

/** An unsaved collection or collection set, created when its form is submitted. */
export class CollectionDraft extends CollectionRuleForm {
  readonly defaults;
  readonly options: Capabilities;
  readonly collectionId = null;
  readonly manualMembersAllowed = false;
  readonly generated = false;
  kind = $state<DraftKind>("collection");
  title = $derived.by(() => this.seed()?.title ?? "");
  collectionGroup = $state("");
  tmdbCollectionId = $derived.by(() => this.seed()?.tmdb_id ?? null);
  /** The rule starts over as the seed and the libraries arrive; edits follow them. */
  rule = $derived.by(() => {
    const seed = this.seed();
    const rule = $state({
      ...DEFAULT_COLLECTION_RULE,
      libraries: this.startingLibraries(seed),
    });
    return rule;
  });
  /** The group a new set saves: its defaults and what it creates. */
  readonly set: CollectionGroupForm;
  readonly request = createMutation(() => createCollectionsMutation());
  /** OvertureDB's presets, whose collections and sets fill the form. */
  readonly presets = createQuery(() => listCollectionPresetsOptions());
  readonly fileRequest = createMutation(() => readCollectionPresetFileMutation());
  /** A collections file read from disk, listed as a preset is. */
  file = $state.raw<PresetListing | null>(null);
  /** What filled the form in, whose art and group defaults saving takes along. */
  preset = $state.raw<PresetChoice | null>(null);
  private readonly feedback = createNotifier();
  private readonly groups = createQuery(() => listCollectionGroupsOptions());
  private readonly collections = createQuery(() => ({
    ...listCollectionsOptions(),
    enabled: this.kind === "set",
  }));

  protected readonly libraries: () => LibrarySectionRead[];
  private readonly seed: () => TmdbCollectionResponse | null;

  constructor(libraries: () => LibrarySectionRead[], seed: () => TmdbCollectionResponse | null) {
    super();
    this.libraries = libraries;
    this.seed = seed;
    const queries = this.formQueries();
    this.defaults = queries.defaults;
    this.options = queries.options;
    this.set = new CollectionGroupForm(libraries, () => []);
  }

  typeOf(libraryId: string): MediaType {
    return this.libraries().find((library) => library.id === libraryId)?.media_type ?? "movie";
  }
  /** A franchise holds movies, so a seeded form starts with its only movie library. */
  private startingLibraries(
    seed: TmdbCollectionResponse | null,
  ): CollectionLibraryCriteriaOutput[] {
    const candidates = seed
      ? this.libraries().filter((library) => library.media_type === "movie")
      : this.libraries();
    const [only, ...others] = candidates;
    return only && others.length === 0
      ? [{ library_id: only.id, criteria: this.fallbackCriteria(seed) }]
      : [];
  }
  private fallbackCriteria(seed: TmdbCollectionResponse | null) {
    return seed ? franchiseCriteria(seed.tmdb_id) : emptyGroup();
  }
  /** Choose a library in Setup, which a new set spans as well. */
  setLibrary(libraryId: string, chosen: boolean) {
    const seed = this.typeOf(libraryId) === "movie" ? this.seed() : null;
    this.chooseLibrary(libraryId, chosen, this.fallbackCriteria(seed));
    this.set.setLibrary(libraryId, chosen);
  }
  /** The group a set saves into: the one named, or else the dimension's name. */
  get setGroup() {
    const dimension = this.set.generator?.dimension;
    return (
      this.collectionGroup.trim() ||
      this.set.dimensions.find((entry) => entry.dimension === dimension)?.label ||
      ""
    );
  }
  get busy() {
    return this.request.isPending;
  }
  /** The groups that are sets, with what each splits by. */
  private get sets() {
    return (this.groups.data ?? []).flatMap((group) =>
      group.set ? [{ group: group.name, ...group.set }] : [],
    );
  }

  get groupHint(): string | null {
    const set = this.sets.find((entry) => sameName(entry.group, this.collectionGroup));
    return set
      ? `"${set.group}" is a set that splits by ${dimensionLabel(set.dimension)}; this collection sits beside the ones it makes and inherits the group's defaults.`
      : null;
  }

  get setNotices(): SetNotice[] {
    const name = this.setGroup;
    if (this.kind !== "set" || !name) return [];
    if (sameName(UNMANAGED_GROUP, name)) {
      return [
        {
          tone: "error",
          title: `"${name}" is reserved`,
          message: "Overture keeps it for the collections it does not manage; name another group.",
        },
      ];
    }
    const sets = this.sets;
    const existing = sets.find((set) => sameName(set.group, name));
    if (existing) {
      return [
        {
          tone: "error",
          title: `"${existing.group}" already is a set`,
          message: `It splits ${librarySummary(existing.library_ids, this.libraries())} by ${dimensionLabel(existing.dimension)}. Edit that set on its group's page, or name another group.`,
          group: existing.group,
        },
      ];
    }
    const notices: SetNotice[] = [];
    const held = (this.collections.data ?? []).filter(
      (row) => row.managed && row.collection_group !== null && sameName(row.collection_group, name),
    );
    if (held.length > 0) {
      const others = held.length === 1 ? "a collection" : `${held.length} collections`;
      notices.push({
        tone: "info",
        title: `"${held[0]?.collection_group}" already holds ${others}`,
        message:
          "They stay in the group beside the set's collections. A value whose title one of them has is skipped until one is renamed; the preview names those values.",
      });
    }
    for (const set of sets) {
      const shared = set.library_ids.filter((id) => this.libraryIds.includes(id));
      if (set.dimension !== this.set.generator?.dimension || shared.length === 0) continue;
      notices.push({
        tone: "warning",
        title: `"${set.group}" already splits by ${dimensionLabel(set.dimension)}`,
        message: `It covers ${librarySummary(shared, this.libraries())}, so this set makes a second collection per value there. Narrow one of them with criteria, or edit that set instead.`,
        group: set.group,
      });
    }
    return notices;
  }

  /** Why the form cannot be saved yet, or null when it can. */
  get blocker(): string | null {
    if (this.libraryIds.length === 0) return "Choose a library";
    if (this.kind === "set") {
      return this.setGroup
        ? (this.setNotices.find((notice) => notice.tone === "error")?.title ?? null)
        : "Name the set's group";
    }
    if (!this.title.trim()) return "Enter a title";
    if (!this.collectionGroup.trim()) return "Choose a group";
    return null;
  }

  selectKind(kind: DraftKind) {
    this.kind = kind;
    if (kind !== "set") return;
    this.set.generator ??= {
      ...structuredClone(DEFAULT_GENERATOR),
      library_ids: this.libraryIds,
    };
    const dimension = this.set.dimensions.find(
      (entry) => entry.dimension === this.set.generator?.dimension,
    );
    if (dimension && !this.collectionGroup) this.chooseDimension(dimension);
  }

  /**
   * Split the set by a dimension: it names the group, unless one was typed,
   * and starts the set and its collections with the dimension's defaults.
   */
  chooseDimension(dimension: CollectionDimensionRead) {
    const previous = this.set.dimensions.find(
      (entry) => entry.dimension === this.set.generator?.dimension,
    );
    if (!this.collectionGroup.trim() || this.collectionGroup === previous?.label) {
      this.collectionGroup = dimension.label;
    }
    this.set.chooseDimension(dimension);
  }

  /** Read a collections file exported from Overture, offering its items beside the presets. */
  async loadFile(file: File) {
    this.feedback.clear();
    const body = parsedJson(await file.text());
    if (!isCollectionsFile(body)) {
      this.feedback.error(`${file.name} is not a collections file exported from Overture`);
      return;
    }
    await this.feedback.attempt(`Could not read ${file.name}`, async () => {
      this.file = await this.fileRequest.mutateAsync({ body });
    });
  }

  /** Fill the form with a preset's collection or set; everything stays editable. */
  applyPreset(preset: PresetChoice) {
    const { addition } = preset;
    this.preset = preset;
    this.kind = addition.kind;
    this.lastCriteria.clear();
    if (addition.kind === "set") {
      this.set.reset(addition.policy);
      const rule = $state({
        ...DEFAULT_COLLECTION_RULE,
        libraries: this.set.libraryIds.map((id) => ({ library_id: id, criteria: emptyGroup() })),
      });
      this.rule = rule;
      this.collectionGroup = addition.group;
      return;
    }
    const rule = $state(addition.rule);
    this.rule = rule;
    this.title = addition.title;
    this.collectionGroup = addition.collection_group ?? "";
    this.tmdbCollectionId = addition.tmdb_collection_id;
  }

  /** What saving creates: what filled the form in, as it was edited. */
  private get addition(): AdditionInput {
    const filled = this.preset?.addition;
    return this.kind === "set"
      ? {
          ...(filled?.kind === "set" && filled),
          kind: "set",
          group: this.setGroup,
          policy: $state.snapshot(this.set.current),
        }
      : {
          ...(filled?.kind === "collection" && filled),
          kind: "collection",
          ...this.body(),
        };
  }

  /** Create *items* in one request, each saved whole or refused. */
  private async create(items: AdditionInput[]) {
    const added = await this.request.mutateAsync({ body: { items } });
    // Joining a group can give it defaults or make it a set.
    forgetGroupPolicies();
    return added.items;
  }

  /** Save in Overture; with `sync`, then open Sync with only what was saved chosen. */
  async save(sync = false) {
    if (this.busy) return false;
    const { addition } = this;
    const name = addition.kind === "set" ? addition.group : addition.title;
    return this.feedback.attempt(`Could not save "${name}"`, async () => {
      const added = await this.create([addition]);
      for (const each of added) await this.open(each, sync);
    });
  }

  /** Open what saving created, throwing why it was refused. */
  private async open(
    { name, collection_id: id, error, art_error }: AddedCollection,
    sync: boolean,
  ) {
    if (error !== null) throw new Error(error);
    if (id === null) goToGroup(name);
    else goToCollection({ id, title: name });
    if (art_error !== null) {
      this.feedback.error(`"${name}" was saved, but not its art: ${art_error}`);
    }
    if (sync) await openSync(id === null ? { groups: [name] } : { collectionIds: [id] });
    else if (id === null) {
      this.feedback.success(
        `Saved "${name}". Sync the group to put its collections on the server.`,
      );
    }
  }

  /**
   * Save each of *presets* as choosing it alone and saving would, unchanged;
   * one that cannot be saved is named and the rest are saved. Opens the one
   * group they all joined, else the collections.
   */
  async addPresets(presets: PresetChoice[]) {
    if (this.busy) return;
    let saved: AddedCollection[] = [];
    await reportOutcome(
      this.feedback,
      presets.map(({ name }, id) => ({ id, title: name })),
      "Could not add the presets",
      async () => {
        const added = await this.create(presets.map(({ addition }) => addition));
        saved = added.filter(({ error }) => error === null);
        const count = countOf(
          saved.length,
          "preset collection or set",
          "preset collections and sets",
        );
        return {
          done: `Added ${count}.${saved.length > 0 ? " Sync to put them on the server." : ""}`,
          errors: Object.fromEntries(
            added.flatMap(({ error, art_error }, id) => {
              const reason = error ?? (art_error && `saved, but not its art: ${art_error}`);
              return reason ? [[id, reason]] : [];
            }),
          ),
        };
      },
    );
    const [first] = saved;
    if (!first) return;
    if (first.group && saved.every(({ group }) => group === first.group)) goToGroup(first.group);
    else goToCollectionsList();
  }
}
