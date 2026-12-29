import type {
  Agreement,
  CatalogSelections,
  MediaItemSummary,
  MetadataIssue,
  ThemeIdSource,
} from "../../../generated/rest/types.gen";
import {
  METADATA_ISSUES,
  SELECTED_ART_SOURCE_LABELS,
  THEME_ID_SOURCE_LABELS,
} from "../../../generated/settings";
import { present } from "../present";
import { keysOf } from "../records";
import { alphabetical } from "./alphabetical";
import {
  inRange,
  isRangeActive,
  type FilterScope,
  type NumberRange,
  type Predicate,
  type Row,
  type ScopeRows,
  type SelectedArtSource,
  type SidebarMode,
  type SidebarSource,
  type SidebarTab,
} from "./sidebarShared";

/** What the list being filtered is like, which decides the filters it has. */
export type FilterContext<S extends FilterScope = FilterScope> = {
  scope: S;
  source: SidebarSource;
  mode: SidebarMode;
  tab: SidebarTab;
  /** OvertureDB is enabled. */
  catalogEnabled: boolean;
  /** Plex is a media server; only it has smart collections. */
  plex: boolean;
  /** A media server is configured, which collections need. */
  hasServers: boolean;
  /** The titles of the collection filtered by; none until it loads. */
  members: ReadonlySet<number>;
  /** The saved custom filter's test, when it has one. */
  customFilter: Predicate<MediaItemSummary> | null;
};

/** The titled sections of the filters popup, in order. */
export const FILTER_GROUPS = { status: "Status", art: "Art", theme: "Theme music" } as const;
export type FilterGroup = keyof typeof FILTER_GROUPS;

/** What every filter says of itself. */
type FilterDef = {
  label: string;
  /** Whether a list that has the filter's data shows it; every one does without this. */
  shown?: (context: FilterContext) => boolean;
};

/** Whether *row* is one the option *chosen* keeps. */
type Keeps<T> = (row: T, chosen: string) => boolean;

type ChoiceTests = { [S in FilterScope]?: Keeps<ScopeRows[S]> };

/** A filter that picks one option, and its test in each list it applies to. */
type ChoiceDef = FilterDef &
  ChoiceTests & {
    group: FilterGroup;
    options: readonly (readonly [value: string, label: string])[];
  };

type ValueTests = {
  [S in FilterScope]?: (
    filters: FilterState,
    context: FilterContext,
  ) => Predicate<ScopeRows[S]> | null;
};

/** A filter that holds a value, and the test that value makes, or null while it keeps every row. */
type ValueDef = FilterDef &
  ValueTests & {
    /** Its section; without one it is a section of its own. */
    group?: FilterGroup;
  };

/** Tells the rows *test* holds for, which *value* keeps, from the others. */
function is<T>(value: string, test: Predicate<T>): Keeps<T> {
  return (row, chosen) => test(row) === (chosen === value);
}

/** The same test for titles and collections. */
function both<T>(test: T): { library: T; collections: T } {
  return { library: test, collections: test };
}

const ALL = ["all", "All"] as const;
const COMPLETENESS = [ALL, ["complete", "Complete"], ["incomplete", "Incomplete"]] as const;
const PRESENCE = [ALL, ["present", "Present"], ["missing", "Missing"]] as const;
const AGREEMENT = [
  ALL,
  ["matching", "Matching"],
  ["different", "Different"],
] as const satisfies readonly (readonly ["all" | Agreement, string])[];

const showsOnly = ({ tab }: FilterContext) => tab === "show";
const needsCatalog = ({ catalogEnabled }: FilterContext) => catalogEnabled;

/**
 * Whether a slot's selection is OvertureDB's. A title without a catalog entry
 * has nothing to compare, so neither option keeps it.
 */
function agrees(slot: keyof CatalogSelections): Keeps<Row> {
  return (row, chosen) => row.catalog_selections?.[slot] === chosen;
}

/**
 * Every filter that picks one option, in the order its section shows them: the
 * most used first, and those offering the same options together.
 */
export const CHOICE_FILTERS = {
  monitored: {
    label: "Monitor status",
    group: "status",
    options: [ALL, ["monitored", "Monitored"], ["unmonitored", "Unmonitored"]],
    ...both(is<Row>("monitored", (row) => row.monitored)),
  },
  art: {
    label: "Art complete",
    group: "status",
    options: COMPLETENESS,
    ...both(is<Row>("complete", (row) => row.art_status === "complete")),
  },
  seasonPosters: {
    label: "Season posters complete",
    group: "status",
    options: COMPLETENESS,
    shown: showsOnly,
    library: is("complete", (item) => item.season_posters_status === "complete"),
  },
  theme: {
    label: "Theme complete",
    group: "status",
    options: COMPLETENESS,
    ...both(is<Row>("complete", (row) => row.assets.theme.status === "complete")),
  },
  overtureDb: {
    label: "OvertureDB",
    group: "status",
    options: COMPLETENESS,
    shown: needsCatalog,
    ...both(is<Row>("complete", (row) => row.catalog_complete)),
  },
  themerrDb: {
    label: "ThemerrDB",
    group: "status",
    options: COMPLETENESS,
    shown: needsCatalog,
    ...both(is<Row>("complete", (row) => row.catalog_themerrdb)),
  },
  aspectRatio: {
    label: "Aspect ratio",
    group: "status",
    options: [ALL, ["correct", "Correct"], ["incorrect", "Incorrect"]],
    ...both(is<Row>("incorrect", (row) => row.has_incorrect_aspect_ratio)),
  },
  mediaServer: {
    label: "Media server",
    group: "status",
    options: PRESENCE,
    // Items the server removed are not listed, so only unlinked ones are missing.
    library: is("missing", (item) => item.library_ids.length === 0),
    collections: is("missing", (row) => row.withheld),
  },
  collectionSync: {
    label: "Last sync",
    group: "status",
    options: [ALL, ["synced", "Synced"], ["failed", "Failed"]],
    // Only collections with criteria sync.
    collections: (row, chosen) => row.managed && row.sync_failed === (chosen === "failed"),
  },
  collectionSize: {
    label: "Size",
    group: "status",
    options: [ALL, ["empty", "Empty"], ["below_minimum", "Below minimum"]],
    collections: (row, chosen) => (chosen === "empty" ? row.child_count === 0 : row.below_minimum),
  },
  collectionMembers: {
    label: "Management",
    group: "status",
    options: [ALL, ["managed", "Overture"], ["unmanaged", "Unmanaged"]],
    collections: is("managed", (row) => row.managed),
  },
  collectionKind: {
    label: "Kind",
    group: "status",
    options: [ALL, ["regular", "Regular"], ["smart", "Smart"]],
    shown: ({ plex }) => plex,
    collections: is("smart", (row) => row.kind === "smart"),
  },
  collectionOrigin: {
    label: "Made as",
    group: "status",
    options: [ALL, ["single", "One collection"], ["set", "One per value"]],
    collections: is("set", (row) => row.generated_value !== null),
  },
  collectionHolds: {
    label: "Holds",
    group: "status",
    options: [ALL, ["movie", "Movies"], ["show", "Shows"], ["both", "Both"]],
    collections: (row, chosen) =>
      chosen === "both" ? row.media_types.length > 1 : row.media_types.join(",") === chosen,
  },
  hasPoster: {
    label: "Poster",
    group: "status",
    options: PRESENCE,
    overturedb: is("present", (entry) => !!entry.poster_url),
  },
  hasBackground: {
    label: "Background",
    group: "status",
    options: PRESENCE,
    overturedb: is("present", (entry) => !!entry.background_url),
  },
  hasSeasonPosters: {
    label: "Season posters",
    group: "status",
    options: PRESENCE,
    shown: showsOnly,
    overturedb: is("present", (entry) => entry.season_posters > 0),
  },
  hasOverturedbTheme: {
    label: "OvertureDB theme",
    group: "status",
    options: PRESENCE,
    overturedb: is("present", (entry) => !!entry.youtube_id_overturedb),
  },
  hasThemerrdbTheme: {
    label: "ThemerrDB theme",
    group: "status",
    options: PRESENCE,
    overturedb: is("present", (entry) => !!entry.youtube_id_themerrdb),
  },
  hasDraft: {
    label: "Has draft",
    group: "status",
    options: PRESENCE,
    overturedb: is("present", (entry) => entry.has_draft),
  },
  // A TMDB result has none of a title's statuses, so only where it is held can
  // be asked; a collection is looked up only in the list it is searched from.
  inLibrary: {
    label: "In library",
    group: "status",
    options: PRESENCE,
    shown: ({ scope, source, mode }) =>
      scope === "overturedb" || mode === "items" || source === "library",
    overturedb: is(
      "present",
      (entry) => entry.library_item_id !== null || entry.library_collection_id !== null,
    ),
    tmdb: is("present", (result) => result.in_library),
  },
  inOverturedb: {
    label: "In OvertureDB",
    group: "status",
    options: PRESENCE,
    shown: ({ source, mode, catalogEnabled }) =>
      mode === "items" ? catalogEnabled : source === "overturedb",
    tmdb: is("present", (result) => result.in_overturedb),
  },
  catalogPoster: {
    label: "OvertureDB poster",
    group: "art",
    options: AGREEMENT,
    shown: needsCatalog,
    ...both(agrees("poster")),
  },
  catalogBackground: {
    label: "OvertureDB background",
    group: "art",
    options: AGREEMENT,
    shown: needsCatalog,
    ...both(agrees("background")),
  },
  catalogSeasonPosters: {
    label: "OvertureDB season posters",
    group: "art",
    options: AGREEMENT,
    shown: (context) => needsCatalog(context) && showsOnly(context),
    library: agrees("season_posters"),
  },
  catalogTheme: {
    label: "OvertureDB theme",
    group: "theme",
    options: AGREEMENT,
    shown: needsCatalog,
    ...both(agrees("theme")),
  },
} as const satisfies Record<string, ChoiceDef>;
export type ChoiceFilter = keyof typeof CHOICE_FILTERS;

/** A list's filters. Each keeps its place while the list does not show it, narrowing nothing. */
export type FilterState = Record<ChoiceFilter, string> & {
  libraryIds: string[];
  collectionId: number | null;
  /** The saved custom filter applied to the titles, if any. */
  customFilter: number | null;
  themeSources: ThemeIdSource[];
  artSource: { sources: SelectedArtSource[]; artType: ArtFilterSlot };
  metadataIssues: { flags: MetadataIssue[]; mode: "all" | "any" };
  resolution: NumberRange & { artType: ArtFilterSlot };
  themeLength: NumberRange;
};

export const THEME_SOURCES = alphabetical(
  keysOf(THEME_ID_SOURCE_LABELS),
  (source) => THEME_ID_SOURCE_LABELS[source],
);

/** Where an item's selected artwork comes from; OvertureDB's catalog art counts as its own. */
export const ART_SOURCES = alphabetical(
  keysOf(SELECTED_ART_SOURCE_LABELS),
  (source) => SELECTED_ART_SOURCE_LABELS[source],
);

/** The art the art filters look at; a show's season posters count as one. */
export const ART_SLOT_LABELS = {
  poster: "Poster",
  background: "Background",
  season_posters: "Season posters",
} as const;
export type ArtSlot = keyof typeof ART_SLOT_LABELS;

/** Which of a row's art an art filter looks at. */
export const ART_FILTER_SLOTS = {
  any: ["poster", "background", "season_posters"],
  poster: ["poster"],
  background: ["background"],
  season_posters: ["season_posters"],
} as const satisfies Record<string, readonly ArtSlot[]>;
type ArtFilterSlot = keyof typeof ART_FILTER_SLOTS;

/** Where a slot's selected art comes from; collections hold no season posters. */
function slotSources(row: Row, slot: ArtSlot): readonly (string | null)[] {
  if (slot !== "season_posters") return [row.assets[slot].source];
  return "season_posters_sources" in row ? row.season_posters_sources : [];
}

/** A slot's width; season posters are as wide as the narrowest of them. */
function slotWidth(row: Row, slot: ArtSlot): number | null {
  if (slot !== "season_posters") return row.assets[slot].width;
  return "season_posters_width" in row ? row.season_posters_width : null;
}

/** Every metadata issue, by its label. */
export const METADATA_ISSUE_FLAGS = alphabetical(
  keysOf(METADATA_ISSUES),
  (flag) => METADATA_ISSUES[flag].label,
);

/** The metadata issues a list has the data for. */
export function metadataIssuesFor({ scope, tab, catalogEnabled }: FilterContext): MetadataIssue[] {
  return METADATA_ISSUE_FLAGS.filter((flag) => {
    const issue = METADATA_ISSUES[flag];
    return (
      (tab === "show" || !issue.showOnly) &&
      (catalogEnabled || !issue.needsCatalog) &&
      (scope !== "collections" || issue.collections)
    );
  });
}

/** Every filter that holds a value, in the order they are shown. */
export const VALUE_FILTERS = {
  libraries: {
    label: "Libraries",
    ...both(({ libraryIds }: FilterState): Predicate<Row> | null =>
      libraryIds.length === 0
        ? null
        : (row) => row.library_ids.some((id) => libraryIds.includes(id)),
    ),
  },
  customFilter: {
    label: "Custom filter",
    library: ({ customFilter }, context) =>
      customFilter === null ? null : (context.customFilter ?? (() => true)),
  },
  resolution: {
    label: "Art resolution",
    group: "art",
    ...both(({ resolution }: FilterState): Predicate<Row> | null =>
      isRangeActive(resolution)
        ? (row) =>
            ART_FILTER_SLOTS[resolution.artType].some((slot) =>
              inRange(slotWidth(row, slot), resolution),
            )
        : null,
    ),
  },
  artSource: {
    label: "Art source",
    group: "art",
    ...both(({ artSource }: FilterState): Predicate<Row> | null => {
      if (artSource.sources.length === 0) return null;
      const sources = new Set<string | null>(artSource.sources);
      return (row) =>
        ART_FILTER_SLOTS[artSource.artType].some((slot) =>
          slotSources(row, slot).some((source) => sources.has(source)),
        );
    }),
  },
  themeLength: {
    label: "Theme length",
    group: "theme",
    ...both(({ themeLength }: FilterState): Predicate<Row> | null =>
      isRangeActive(themeLength) ? (row) => inRange(row.assets.theme.duration, themeLength) : null,
    ),
  },
  themeSources: {
    label: "Theme source",
    group: "theme",
    library: ({ themeSources }) =>
      themeSources.length === 0
        ? null
        : ({ assets: { theme } }) =>
            !!theme.youtube_id_source && themeSources.includes(theme.youtube_id_source),
  },
  collection: {
    label: "Collection",
    shown: ({ hasServers }) => hasServers,
    library: ({ collectionId }, { members }) =>
      collectionId === null ? null : (item) => members.has(item.id),
  },
  metadataIssues: {
    label: "Metadata issues",
    ...both(({ metadataIssues }: FilterState, context: FilterContext): Predicate<Row> | null => {
      const offered = metadataIssuesFor(context);
      const flags = metadataIssues.flags.filter((flag) => offered.includes(flag));
      if (flags.length === 0) return null;
      return metadataIssues.mode === "any"
        ? (row) => flags.some((flag) => row.metadata_issues.includes(flag))
        : (row) => flags.every((flag) => row.metadata_issues.includes(flag));
    }),
  },
} as const satisfies Record<string, ValueDef>;
export type ValueFilter = keyof typeof VALUE_FILTERS;

function isShown(filter: ChoiceDef | ValueDef, context: FilterContext): boolean {
  return filter[context.scope] !== undefined && (filter.shown?.(context) ?? true);
}

/** The filters a list has that pick one option, in order. */
function shownChoices(context: FilterContext): ChoiceFilter[] {
  return keysOf(CHOICE_FILTERS).filter((key) => isShown(CHOICE_FILTERS[key], context));
}

/** The filters a list has that hold a value, in order. */
export function shownValues(context: FilterContext): ValueFilter[] {
  return keysOf(VALUE_FILTERS).filter((key) => isShown(VALUE_FILTERS[key], context));
}

/** The titled sections a list has, each with the filters it shows. */
export function filterSections(
  context: FilterContext,
): { group: FilterGroup; values: ValueFilter[]; choices: ChoiceFilter[] }[] {
  return keysOf(FILTER_GROUPS)
    .map((group) => {
      const isIn = (filter: ChoiceDef | ValueDef) => filter.group === group;
      return {
        group,
        values: shownValues(context).filter((key) => isIn(VALUE_FILTERS[key])),
        choices: shownChoices(context).filter((key) => isIn(CHOICE_FILTERS[key])),
      };
    })
    .filter(({ values, choices }) => values.length + choices.length > 0);
}

/** The test of each filter that narrows the list; one the list does not show never does. */
export function filterTests<S extends FilterScope>(
  filters: FilterState,
  context: FilterContext<S>,
): Predicate<ScopeRows[S]>[] {
  const { scope } = context;
  const choices = shownChoices(context).filter((key) => filters[key] !== "all");
  return [
    ...choices.map((key): Predicate<ScopeRows[S]> => {
      const tests: ChoiceTests = CHOICE_FILTERS[key];
      const keeps = present<Keeps<ScopeRows[S]>>(tests[scope], "A shown filter's test");
      return (row) => keeps(row, filters[key]);
    }),
    ...shownValues(context).flatMap((key) => {
      const tests: ValueTests = VALUE_FILTERS[key];
      return tests[scope]?.(filters, context) ?? [];
    }),
  ];
}
