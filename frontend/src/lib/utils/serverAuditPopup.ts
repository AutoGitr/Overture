import type { ServerAuditResult } from "../../generated/ws";
import type { SelectableServerAuditResult } from "../stores/serverAuditState.svelte";

/**
 * Whether a fix can act on an audit row: one not yet fixed that names the
 * server copy to fix. A row naming no server, such as a missing local file,
 * or a theme the server cannot say it holds, has nothing there to fix.
 */
export function fixableAuditResult(result: ServerAuditResult): boolean {
  if (result.refreshed || result.server_id == null) return false;
  if (result.kind === "art") return result.art_type !== "theme";
  return (
    !!result.server_item_id &&
    result.status !== "theme_unknown" &&
    (result.item_id != null || result.collection_id != null)
  );
}

/** Fixable art results the user has checked. */
export function selectedArtAuditResults(
  results: SelectableServerAuditResult[],
): SelectableServerAuditResult[] {
  return results.filter(
    (result) => result.kind === "art" && result.selected && fixableAuditResult(result),
  );
}

/** Fixable theme results the user has checked. */
export function selectedThemeAuditResults(
  results: SelectableServerAuditResult[],
): SelectableServerAuditResult[] {
  return results.filter(
    (result) => result.kind === "theme" && result.selected && fixableAuditResult(result),
  );
}

/** Stable key identifying one audit row across result pages and fix runs. */
export function auditRowKey(
  result: Pick<
    ServerAuditResult,
    | "kind"
    | "item_id"
    | "collection_id"
    | "season_id"
    | "art_type"
    | "server_id"
    | "server_item_id"
    | "theme_id"
  >,
): string {
  const server = result.server_id ?? "";
  if (result.collection_id)
    return `collection:${result.collection_id}:${result.art_type}:${server}`;
  if (result.kind === "theme")
    return `theme:${result.item_id}:${result.server_item_id ?? ""}:${result.theme_id ?? ""}:${server}`;
  return `art:${result.item_id}:${result.season_id ?? ""}:${result.art_type}:${server}`;
}
