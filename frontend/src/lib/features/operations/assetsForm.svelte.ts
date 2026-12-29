import { createQuery } from "@tanstack/svelte-query";
import { getCatalogStatusOptions } from "../../../generated/rest/@tanstack/svelte-query.gen";
import type { ArtType, AssetsRequestOutput, RecentUnit } from "../../../generated/rest/types.gen";
import {
  ASSETS_MATCH_THRESHOLD_DEFAULT,
  CATALOG_SOURCES,
  CURRENT_SELECTION,
} from "../../../generated/settings";
import { settingsState } from "../../stores/settingsState.svelte";
import { sidebarState } from "../../stores/sidebarState.svelte";
import { ART_TYPES, assetsInScope } from "../../utils/artTypes";
import { isNumber, isOneOf, isString } from "../../utils/guards";
import { persistedState } from "../../utils/persistedState.svelte";
import {
  availableChoice,
  choosesCollections,
  chosenCollections,
  filterAvailableValues,
  toggleSelectedValue,
  type ChoosableCollection,
  type CollectionChoice,
} from "../../utils/popupSelection";
import { amount, choice, flag, listOf, renameInStoredList } from "../../utils/storage";
import { choosableCollections, collectionGroupNames } from "../collectionGroups.svelte";
import { allLibraries } from "../libraries.svelte";
import {
  ART_SOURCES,
  DEFAULT_ART_SOURCES,
  THEME_SOURCES,
  clampThreshold,
  moveOrderedSource,
  orderedSources,
  type AssetsRequest,
  type UnavailableSources,
} from "./assetsPopup";

const STORAGE_PREFIX = "assetsPopup";

/** Keep a renamed group chosen for the next Assets run. */
export function renameAssetsGroup(name: string, replacement: string): void {
  renameInStoredList(`${STORAGE_PREFIX}_collectionGroups`, name, replacement);
}

/** The sources one kind of run can try, as the user orders and chooses them. */
class RunSources<T extends string> {
  private readonly known: readonly T[];
  /** Why each source that cannot be used now cannot be. */
  private readonly unavailable: () => UnavailableSources;
  private readonly stored;

  constructor(
    kind: "art" | "theme",
    known: readonly T[],
    defaults: readonly T[],
    unavailable: () => UnavailableSources,
  ) {
    const chosen = listOf(isOneOf(known), [...defaults]);
    this.known = known;
    this.unavailable = unavailable;
    this.stored = persistedState(`${STORAGE_PREFIX}_${kind}Sources`, {
      order: (stored) => orderedSources(listOf(isOneOf(known), [])(stored), known),
      chosen,
    });
  }

  get order(): readonly T[] {
    return this.stored.order;
  }

  get chosen(): readonly T[] {
    return this.stored.chosen;
  }

  /** The sources a run tries, in order. One that is off stays chosen, and is only left out. */
  get active(): T[] {
    return this.order.filter(
      (source) =>
        source === CURRENT_SELECTION ||
        (this.chosen.includes(source) && this.unavailable()[source] === undefined),
    );
  }

  readonly toggle = (source: T): void => {
    this.stored.chosen = toggleSelectedValue(this.stored.chosen, source);
  };

  readonly move = (source: T, target: T): void => {
    this.stored.order = moveOrderedSource(this.stored.order, source, target);
  };

  /** Choose the sources of a saved order, in that order. */
  load(order: readonly T[]): void {
    this.stored.order = orderedSources(order, this.known);
    this.stored.chosen = [...order];
  }

  save(): void {
    this.stored.save();
  }
}

/**
 * The Assets run the user is setting up: its remembered options, what they
 * select, and the request they make. Create it during component initialisation.
 */
export class AssetsForm {
  readonly config = persistedState(STORAGE_PREFIX, {
    selectedLibraries: listOf(isString, []),
    /** Runs over what the sidebar lists, in place of the libraries and collections. */
    useSidebarItems: flag(false),
    allCollections: flag(false),
    collectionGroups: listOf(isString, []),
    collectionIds: listOf(isNumber, []),
    includeUnmonitored: flag(false),
    enableArt: flag(true),
    enableThemes: flag(true),
    artTypes: listOf(isOneOf(ART_TYPES), []),
    threshold: (stored) => clampThreshold(amount(ASSETS_MATCH_THRESHOLD_DEFAULT)(stored)),
    skipRecentVal: amount(0),
    skipRecentUnit: choice<RecentUnit>(["hours", "days"], "hours"),
  });

  readonly libraries;
  readonly catalogStatus;
  /** The collection groups a run can choose. */
  readonly collectionGroups: () => string[];
  /** The collections a run can choose one by one. */
  readonly collections: () => ChoosableCollection[];

  constructor(isActive: () => boolean) {
    this.libraries = allLibraries(isActive);
    this.catalogStatus = createQuery(() => ({
      ...getCatalogStatusOptions(),
      enabled: isActive(),
    }));
    const offersCollections = () => isActive() && settingsState.hasServers;
    this.collectionGroups = collectionGroupNames(offersCollections);
    this.collections = choosableCollections(offersCollections);
  }

  /** Why each source that whatever provides it being off makes unavailable is, by its key. */
  readonly unavailableSources: UnavailableSources = $derived.by(() => ({
    ...(!this.catalogStatus.data?.enabled &&
      Object.fromEntries(CATALOG_SOURCES.map((source) => [source, "enable OvertureDB first"]))),
    ...(!settingsState.current.mediux_art && { mediux: "turned off in Settings" }),
  }));

  readonly artSources = new RunSources(
    "art",
    ART_SOURCES,
    DEFAULT_ART_SOURCES,
    () => this.unavailableSources,
  );
  readonly themeSources = new RunSources(
    "theme",
    THEME_SOURCES,
    THEME_SOURCES,
    () => this.unavailableSources,
  );

  /** Every library a run can cover. */
  readonly offeredLibraries = $derived.by(() => this.libraries.data ?? []);
  private readonly libraryIds = $derived(this.offeredLibraries.map(({ id }) => id));

  /** The saved library choice, less libraries the server no longer has. */
  readonly selectedLibraries = $derived.by(() =>
    filterAvailableValues(this.config.selectedLibraries, this.libraryIds),
  );

  /** The saved collection choice, less what no longer exists. */
  readonly collectionChoice = $derived.by(() =>
    availableChoice(
      {
        all: this.config.allCollections,
        groups: this.config.collectionGroups,
        ids: this.config.collectionIds,
      },
      this.collectionGroups(),
      this.collections(),
    ),
  );

  /** Collections chosen in the form, beside any libraries. */
  readonly collectionsChosen = $derived(
    !this.config.useSidebarItems && choosesCollections(this.collectionChoice),
  );

  /** The run covers collections, from the form or the sidebar. */
  readonly collectionScope = $derived(
    this.collectionsChosen || (this.config.useSidebarItems && sidebarState.collections !== null),
  );

  // Collections have no seasons, so only a show library offers season art.
  readonly hasShowLibraries = $derived.by(() =>
    this.config.useSidebarItems
      ? sidebarState.collections === null && sidebarState.current?.type === "show"
      : this.offeredLibraries.some(
          ({ id, media_type }) => media_type === "show" && this.selectedLibraries.includes(id),
        ),
  );

  /** Something is chosen for the run to cover. */
  readonly hasSelectedLibraries = $derived.by(() =>
    this.config.useSidebarItems
      ? !!sidebarState.current?.itemIds.length || !!sidebarState.collections?.collectionIds.length
      : this.collectionsChosen || this.selectedLibraries.length > 0,
  );

  /** The chosen art types the selection has items for: season posters need shows. */
  readonly artTypesToRun = $derived(
    assetsInScope(this.config.artTypes, {
      hasSelection: this.hasSelectedLibraries,
      hasShows: this.hasShowLibraries,
    }),
  );

  /** Why the run cannot start yet, or null when it can. */
  readonly blocker = $derived.by(() => {
    const { enableArt, enableThemes } = this.config;
    if (!this.hasSelectedLibraries) return "Choose a library or collections";
    if (!enableArt && !enableThemes) return "Turn on Art or Themes";
    if (enableArt && this.artTypesToRun.length === 0) return "Choose an art type";
    return null;
  });

  /** What the run covers: the sidebar's rows alone, or the chosen libraries and collections. */
  private scope(): Partial<AssetsRequest> {
    if (!this.config.useSidebarItems) {
      return {
        library_ids: this.selectedLibraries,
        all_collections: this.collectionChoice.all,
        ...chosenCollections(this.collectionChoice),
      };
    }
    return sidebarState.collections
      ? { collection_ids: sidebarState.collections.collectionIds }
      : { item_ids: sidebarState.current?.itemIds };
  }

  request(): AssetsRequest {
    const { config } = this;
    return {
      ...this.scope(),
      include_unmonitored: config.includeUnmonitored,
      skip_recent_val: config.skipRecentVal,
      skip_recent_unit: config.skipRecentUnit,
      art: config.enableArt
        ? {
            art_types: this.artTypesToRun,
            source_order: this.artSources.active,
            threshold: config.threshold,
          }
        : null,
      themes: config.enableThemes ? { source_order: this.themeSources.active } : null,
    };
  }

  /** Run over the chosen libraries, in place of the sidebar's selection. */
  chooseLibraries(ids: string[]): void {
    this.config.useSidebarItems = false;
    this.config.selectedLibraries = ids;
  }

  /** Run the chosen collections beside any libraries, in place of the sidebar's selection. */
  chooseCollections(chosen: CollectionChoice): void {
    this.config.useSidebarItems = false;
    this.config.allCollections = chosen.all;
    this.config.collectionGroups = chosen.groups;
    this.config.collectionIds = chosen.ids;
  }

  toggleArtType(type: ArtType): void {
    this.config.artTypes = toggleSelectedValue(this.config.artTypes, type);
  }

  /** Remember the options for the next visit. */
  save(): void {
    this.config.save();
    this.artSources.save();
    this.themeSources.save();
  }

  /** Load a saved schedule's options into the form, to edit them. */
  load(saved: AssetsRequestOutput): void {
    const { config } = this;
    config.selectedLibraries = saved.library_ids;
    this.chooseCollections({
      all: saved.all_collections,
      groups: saved.collection_groups ?? [],
      ids: saved.collection_ids ?? [],
    });
    config.includeUnmonitored = saved.include_unmonitored;
    config.skipRecentVal = saved.skip_recent_val;
    config.skipRecentUnit = saved.skip_recent_unit;
    config.enableArt = !!saved.art;
    config.enableThemes = !!saved.themes;
    if (saved.art) {
      config.artTypes = saved.art.art_types;
      config.threshold = saved.art.threshold;
      this.artSources.load(saved.art.source_order);
    }
    if (saved.themes) this.themeSources.load(saved.themes.source_order);
  }
}
