/** State for the audit job. */
import { ASSET_LABELS, AUDIT_STATUS_LABELS } from "../../generated/settings";
import type { AuditProgressEvent, AuditResult } from "../../generated/ws";

import { CollectingJobState, type Selectable } from "./collectingJobState.svelte";
import { settingsState } from "./settingsState.svelte";

export type SelectableAuditResult = Selectable<AuditResult>;

/**
 * Whether a fix can act on an audit row: one not yet fixed that names the
 * server copy to fix. A row naming no server, such as a missing local file,
 * or a theme the server cannot say it holds, has nothing there to fix.
 */
export function fixableAuditResult(result: AuditResult): boolean {
  if (result.refreshed || result.server_id == null) return false;
  if (result.kind === "art") return result.art_type !== "theme";
  return (
    !!result.server_item_id &&
    result.status !== "theme_unknown" &&
    (result.item_id != null || result.collection_id != null)
  );
}

/** Stable key identifying one audit row across result pages and fix runs. */
export function auditRowKey(
  result: Pick<
    AuditResult,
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
  if (result.collection_id) {
    return `collection:${result.collection_id}:${result.art_type}:${server}`;
  }
  if (result.kind === "theme") {
    return `theme:${result.item_id}:${result.server_item_id ?? ""}:${result.theme_id ?? ""}:${server}`;
  }
  return `art:${result.item_id}:${result.season_id ?? ""}:${result.art_type}:${server}`;
}

/** The group of the results about one media server, named as it is configured now. */
function serverGroup(serverId: number, name: string | null | undefined) {
  const server = settingsState.server(serverId);
  return [`server:${serverId}`, settingsState.serverTitle(serverId, name), server?.type] as const;
}

class AuditState extends CollectingJobState<AuditProgressEvent, AuditResult> {
  constructor() {
    super({
      items: (event) => event.results,
      found: (event) => event.results_found,
      groupsOf: (result) => [
        [`type:${result.art_type}`, ASSET_LABELS[result.art_type]],
        [`status:${result.status}`, AUDIT_STATUS_LABELS[result.status]],
        ...(result.server_id == null ? [] : [serverGroup(result.server_id, result.server)]),
      ],
      groupOrder: [
        ...Object.keys(ASSET_LABELS).map((type) => `type:${type}`),
        ...Object.keys(AUDIT_STATUS_LABELS).map((status) => `status:${status}`),
      ],
      failureMessage: "Audit failed",
      actionable: fixableAuditResult,
    });
  }

  /** Forget the last fix outcome of the rows *keys* names, as a new fix begins. */
  clearRefreshErrors(keys: ReadonlySet<string>) {
    this.items = this.items.map((result) =>
      keys.has(auditRowKey(result)) ? { ...result, refresh_error: null } : result,
    );
  }
}

export const auditState = new AuditState();
