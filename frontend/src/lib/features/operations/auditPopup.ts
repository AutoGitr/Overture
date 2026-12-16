import type { AuditResult } from "../../../generated/ws";
import { collectionViewHref, itemViewHref } from "../../router/routes";
import { fixableAuditResult, type SelectableAuditResult } from "../../stores/auditState.svelte";

/** A link to the art or theme an audit row is about; null when what it names is gone. */
export function auditResultHref(result: AuditResult): string | null {
  const { item_id, collection_id, media_type, season_num, title, art_type } = result;
  const mode = art_type === "theme" ? "themes" : "art";
  const background = art_type === "background";
  if (collection_id != null) {
    const collection = { id: collection_id, title };
    return collectionViewHref(collection, mode, background ? "background" : "poster");
  }
  if (item_id == null || media_type == null) return null;
  return itemViewHref(
    { id: item_id, title, media_type },
    { mode, artSubTab: background ? "background" : "poster", drillSeasonNum: season_num },
  );
}

/** Fixable art results the user has checked. */
export function selectedArtAuditResults(results: SelectableAuditResult[]): SelectableAuditResult[] {
  return results.filter(
    (result) => result.kind === "art" && result.selected && fixableAuditResult(result),
  );
}

/** Fixable theme results the user has checked. */
export function selectedThemeAuditResults(
  results: SelectableAuditResult[],
): SelectableAuditResult[] {
  return results.filter(
    (result) => result.kind === "theme" && result.selected && fixableAuditResult(result),
  );
}
