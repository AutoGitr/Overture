import { createContext } from "svelte";
import { SvelteMap } from "svelte/reactivity";
import { isRecord } from "../utils/guards";
import { readJson, writeJson } from "../utils/storage";

const STORAGE_KEY = "sections_open_by_view";

/** Each view's section and whether it is open. */
function storedSections(stored: unknown): [string, boolean][] {
  return Object.entries(isRecord(stored) ? stored : {}).filter(
    (entry): entry is [string, boolean] => typeof entry[1] === "boolean",
  );
}

/**
 * Which collapsible sections of one view are open.
 *
 * The view owns the choices, so a section remounted by a refetch or a keyed
 * block keeps the one made there, and every new view starts as it declares.
 * Only a view given a name to remember them by keeps them across visits and
 * reloads.
 */
export class SectionView {
  readonly #open: SvelteMap<string, boolean>;
  /** Whether a section, by title, is open until someone opens or closes it. */
  private readonly startsOpen: (title: string) => boolean;
  /** The name the view keeps its choices under. */
  private readonly remembered?: string;

  constructor(startsOpen: (title: string) => boolean, remembered?: string) {
    this.startsOpen = startsOpen;
    this.remembered = remembered;
    const prefix = `${remembered}/`;
    this.#open = new SvelteMap(
      remembered === undefined
        ? []
        : readJson(STORAGE_KEY, storedSections)
            .filter(([key]) => key.startsWith(prefix))
            .map(([key, open]) => [key.slice(prefix.length), open]),
    );
  }

  isOpen(title: string): boolean {
    return this.#open.get(title) ?? this.startsOpen(title);
  }

  setOpen(title: string, open: boolean) {
    this.#open.set(title, open);
    if (this.remembered === undefined) return;
    const prefix = `${this.remembered}/`;
    writeJson(STORAGE_KEY, {
      ...Object.fromEntries(
        readJson(STORAGE_KEY, storedSections).filter(([key]) => !key.startsWith(prefix)),
      ),
      ...Object.fromEntries([...this.#open].map(([key, value]) => [`${prefix}${key}`, value])),
    });
  }
}

/** The sections of the view a component is shown in. */
export const [getSectionView, setSectionView] = createContext<SectionView>();

/** The sections a collection or group opens with: what it is and what it holds. */
const CONFIGURE_OPEN = new Set(["Unmanaged", "Setup", "Content"]);

/**
 * A collection's or group's sections, saved or new: each time one is opened,
 * Setup and Content are open and every other section is closed.
 */
export function configureSections(): SectionView {
  return new SectionView((title) => CONFIGURE_OPEN.has(title));
}
