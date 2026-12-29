import FolderPen from "@lucide/svelte/icons/folder-pen";
import Image from "@lucide/svelte/icons/image";
import RefreshCw from "@lucide/svelte/icons/refresh-cw";
import ShieldCheck from "@lucide/svelte/icons/shield-check";
import type { JobKind } from "../../generated/rest/types.gen";
import { JOB_STATES } from "./jobStates.svelte";
import type { OperationsTab } from "./uiState.svelte";
import { keysOf } from "../utils/records";

/** One of the operations the Operations window runs, with the jobs behind it. */
export type Operation = {
  readonly label: string;
  readonly icon: typeof Image;
  /** What the operation does, for its tab's description. */
  readonly about: string;
  /** What its start button says. */
  readonly startLabel: string;
  readonly jobs: readonly JobKind[];
  /** Whether one of its jobs runs now. */
  readonly running: boolean;
  /** Whether its tab holds a run's results. */
  readonly hasRun: boolean;
};

function operation(details: Omit<Operation, "running" | "hasRun">): Operation {
  const states = details.jobs.map((kind) => JOB_STATES[kind]);
  return {
    ...details,
    get running() {
      return states.some((state) => state.running);
    },
    get hasRun() {
      return states.some((state) => state.hasRun);
    },
  };
}

/** Each operation, in the order its tab and button are shown. */
export const OPERATIONS: Readonly<Record<OperationsTab, Operation>> = {
  assets: operation({
    label: "Assets",
    icon: Image,
    about:
      "Finds and downloads art and theme music for the chosen libraries or sidebar items. " +
      "Sources are tried top to bottom and the first match wins. Files you already have are " +
      "kept unless you choose otherwise.",
    startLabel: "Run now",
    jobs: ["assets_art", "assets_themes"],
  }),
  sync: operation({
    label: "Sync",
    icon: RefreshCw,
    about:
      "Imports your media server's libraries into Overture: new items, metadata, paths and " +
      "local files. Items the server no longer lists are hidden, never deleted from disk. " +
      "Also checks TMDB for new seasons of saved shows.",
    startLabel: "Run now",
    jobs: ["sync"],
  }),
  renamer: operation({
    label: "Renamer",
    icon: FolderPen,
    about:
      "Finds misnamed art and theme files in your media folders, then renames the ones you " +
      "select. Art types are guessed from image size, so check each suggestion first. " +
      "Nothing is downloaded or converted.",
    startLabel: "Scan",
    jobs: ["renamer"],
  }),
  audit: operation({
    label: "Audit",
    icon: ShieldCheck,
    about:
      "Checks that your media server shows the same art and themes as your local files, " +
      "then lets you refresh the ones that differ. Only monitored items with local files " +
      "are checked.",
    startLabel: "Audit server",
    jobs: ["audit", "audit_fix"],
  }),
};

export const OPERATION_TABS = keysOf(OPERATIONS);

/** Operations that read or change the media server, so MEDIA_SERVERS=none has none. */
const SERVER_OPERATIONS: ReadonlySet<OperationsTab> = new Set(["sync", "audit"]);

/** The operations offered with or without a media server. */
export function availableOperations(mediaServer: boolean): OperationsTab[] {
  return OPERATION_TABS.filter((tab) => mediaServer || !SERVER_OPERATIONS.has(tab));
}
