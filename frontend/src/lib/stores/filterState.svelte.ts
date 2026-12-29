import {
  ART_FILTER_SLOTS,
  ART_SOURCES,
  CHOICE_FILTERS,
  METADATA_ISSUE_FLAGS,
  THEME_SOURCES,
  type FilterState,
} from "../utils/sidebar/sidebarFilters";
import type { NumberRange } from "../utils/sidebar/sidebarShared";
import { isRecord, isString } from "../utils/guards";
import { keysOf, mapKeys } from "../utils/records";
import { readJson, stringOption, writeJson } from "../utils/storage";
import { uiState } from "./uiState.svelte";

const METADATA_ISSUE_MODES = ["all", "any"] as const;
const ART_FILTER_TYPES = keysOf(ART_FILTER_SLOTS);

const STORED_AS = { collections: "collection", overturedb: "catalog", tmdb: "tmdb" } as const;

function record(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function stringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter(isString) : [];
}

function allowedValues<T extends string>(value: unknown, allowed: readonly T[]): T[] {
  const values = stringArray(value);
  return allowed.filter((entry) => values.includes(entry));
}

function bound(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null;
}

function numberRange(value: unknown): NumberRange {
  const source = record(value);
  return { min: bound(source.min), max: bound(source.max) };
}

/** A stored row's ID, or null for anything else. */
function savedId(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) ? value : null;
}

function normalizeFilters(value: unknown): FilterState {
  const source = record(value);
  const metadataIssues = record(source.metadataIssues);
  const resolution = record(source.resolution);
  const artSource = record(source.artSource);

  return {
    ...mapKeys(CHOICE_FILTERS, (key) => {
      const allowed = CHOICE_FILTERS[key].options.map(([option]) => option);
      return stringOption<string>(source[key], allowed, "all");
    }),
    libraryIds: stringArray(source.libraryIds),
    collectionId: savedId(source.collectionId),
    customFilter: savedId(source.customFilter),
    themeSources: allowedValues(source.themeSources, THEME_SOURCES),
    artSource: {
      sources: allowedValues(artSource.sources, ART_SOURCES),
      artType: stringOption(artSource.artType, ART_FILTER_TYPES, "any"),
    },
    metadataIssues: {
      flags: allowedValues(metadataIssues.flags, METADATA_ISSUE_FLAGS),
      mode: stringOption(metadataIssues.mode, METADATA_ISSUE_MODES, "all"),
    },
    resolution: {
      artType: stringOption(resolution.artType, ART_FILTER_TYPES, "any"),
      ...numberRange(resolution),
    },
    themeLength: numberRange(source.themeLength),
  };
}

export function defaultFilters(): FilterState {
  return normalizeFilters({});
}

function loadFilters(key: string): FilterState {
  return readJson(key, normalizeFilters);
}

/** The sidebar's filters: each library tab's and the collections', kept between visits, and the catalog's and TMDB search's for the session. */
class Filters {
  movie = $state<FilterState>(loadFilters("movieFilters"));
  show = $state<FilterState>(loadFilters("showFilters"));
  collection = $state<FilterState>(loadFilters("collectionFilters"));
  catalog = $state<FilterState>(defaultFilters());
  tmdb = $state<FilterState>(defaultFilters());

  /** Which of them the list the sidebar shows has. */
  get #shown(): "movie" | "show" | "collection" | "catalog" | "tmdb" {
    const scope = uiState.listScope;
    return scope === "library" ? uiState.sidebarTab : STORED_AS[scope];
  }

  /** The filters of the list the sidebar shows. */
  get current(): FilterState {
    return this[this.#shown];
  }

  save() {
    writeJson("movieFilters", this.movie);
    writeJson("showFilters", this.show);
    writeJson("collectionFilters", this.collection);
  }

  /** Replace the current list's filters and keep them. */
  set(value: FilterState) {
    // Number inputs can bind zero or negative bounds; those mean "no bound".
    this[this.#shown] = normalizeFilters(value);
    this.save();
  }

  clear() {
    this.set(defaultFilters());
  }
}

export const filterState = new Filters();
