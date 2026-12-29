import { listOf } from "../utils/plural";
import { createMutation } from "@tanstack/svelte-query";
import { removeAssetsMutation } from "../../generated/rest/@tanstack/svelte-query.gen";
import { getRemovalOptions } from "../../generated/rest/sdk.gen";
import type {
  AssetRemoval,
  RemovableAsset,
  RemovalOption,
  RemovalTarget,
} from "../../generated/rest/types.gen";
import {
  createNotifier,
  selectActions,
  type ConfirmChoice,
} from "../stores/notificationState.svelte";
import { keysOf } from "../utils/records";
import { reportOutcome, type Named } from "./bulkOperations";

type RemovalChoice = keyof AssetRemoval;

/** What one removed asset is called: the file type and the plural it takes. */
function files(asset: RemovableAsset, several: boolean): string {
  const noun = asset === "theme" ? "MP3 file" : "image file";
  return several ? `${noun}s` : noun;
}

/** A choice's label and description, worded for what is being removed. */
type Wording = (
  what: string,
  asset: RemovableAsset,
  several: boolean,
) => { label: string; description: string };

/** Each choice, in the order the dialog offers them. */
const CHOICES: Record<RemovalChoice, Wording> = {
  forget: (what, asset) => ({
    label: "Forget the selection",
    description: `Overture no longer chooses ${what}; ${asset === "theme" ? "the MP3" : "the image"} stays in the media folder and on the server.`,
  }),
  delete_file: (what, asset, several) => ({
    label: `Delete the local ${files(asset, several)}`,
    description: `Deletes ${what} from the media folder.`,
  }),
  delete_from_server: (what) => ({
    label: "Delete from the media server",
    description: `Deletes the copy of ${what} the media server shows.`,
  }),
};

/** What a choice would change: how many of several targets, or nothing said for one. */
function detail(option: RemovalOption, description: string, several: boolean): string {
  return several ? `${description} Applies to ${option.count}.` : description;
}

function hasSeveral(target: RemovalTarget): boolean {
  return (target.item_ids?.length ?? 0) + (target.collection_ids?.length ?? 0) > 1;
}

/**
 * Ask what removing *target*'s asset should remove, offering only what applies
 * to it as things stand; resolves the removal, or `null` when cancelled.
 *
 * @param what Names the asset in the dialog, such as "the poster".
 */
async function askRemoval(target: RemovalTarget, what: string): Promise<AssetRemoval | null> {
  const options = await getRemovalOptions({ body: target });
  const many = hasSeveral(target);
  const choices: ConfirmChoice<RemovalChoice>[] = keysOf(CHOICES).map((value) => {
    const { label, description } = CHOICES[value](what, target.asset, many);
    return {
      value,
      label,
      description: detail(options[value], description, many),
      unavailable: options[value].unavailable,
    };
  });
  const chosen = await selectActions({
    title: `Remove ${what}?`,
    message: `Choose what to remove, in any combination. Only ${files(target.asset, true)} are deleted.`,
    confirmLabel: "Remove",
    destructive: true,
    choices,
    initial: options.forget.unavailable ? [] : ["forget"],
  });
  if (!chosen) return null;
  return {
    forget: chosen.includes("forget"),
    delete_file: chosen.includes("delete_file"),
    delete_from_server: chosen.includes("delete_from_server"),
  };
}

/** What a removal did to *what*, naming each part it carried out. */
function removedMessage(what: string, removal: AssetRemoval, many: boolean): string {
  const done = [
    removal.forget && "forgot the selection",
    removal.delete_file && `deleted the local ${many ? "files" : "file"}`,
    removal.delete_from_server && `deleted the media server's ${many ? "copies" : "copy"}`,
  ].filter((part): part is string => typeof part === "string");
  return `Removed ${what}: ${listOf(done)}.`;
}

/** Removes art and themes. Create it during component initialisation. */
export class AssetRemover {
  readonly #feedback = createNotifier();
  readonly #request = createMutation(() => removeAssetsMutation());

  /** The asset being removed, if any. */
  get removing(): RemovableAsset | null {
    return this.#request.isPending ? this.#request.variables.body.target.asset : null;
  }

  /**
   * Ask what of an asset to remove, remove it and report; does nothing while
   * another is being removed.
   *
   * @param records The records *target* names.
   * @param what Names the asset of so many records, such as "the poster".
   */
  async remove(
    records: readonly Named[],
    target: RemovalTarget,
    what: (count: number) => string,
  ): Promise<void> {
    if (this.removing) return;
    await reportOutcome(this.#feedback, records, "Removal failed", async () => {
      const removal = await askRemoval(target, what(records.length));
      if (!removal) return null;
      const { ids, errors } = await this.#request.mutateAsync({ body: { target, removal } });
      const many =
        records.length > 1 ||
        target.asset === "art" ||
        (target.asset === "season_poster" && !target.season_id);
      return { done: removedMessage(what(ids.length), removal, many), errors };
    });
  }
}
