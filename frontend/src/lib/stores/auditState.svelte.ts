/** State for the audit job. */
import { ASSET_LABELS, AUDIT_STATUS_LABELS } from "../../generated/settings";
import type { AuditResult } from "../../generated/rest/types.gen";

import { CollectingJobState, type Selectable } from "./collectingJobState.svelte";
import { settingsState } from "./settingsState.svelte";

export type SelectableAuditResult = Selectable<AuditResult>;

/**
 * Whether a fix can act on a finding: one not yet fixed that names the server
 * copy to fix, as a missing local file does not. A theme's server must also be
 * able to say it holds one.
 */
function fixable(result: AuditResult): boolean {
  if (result.refreshed || result.server_id == null) return false;
  if (result.kind === "art") return true;
  return !!result.server_item_id && result.status !== "theme_unknown";
}

/** The group of the results about one media server, named as it is configured now. */
function serverGroup(serverId: number, name: string | null | undefined) {
  const server = settingsState.server(serverId);
  return [`server:${serverId}`, settingsState.serverTitle(serverId, name), server?.type] as const;
}

class AuditState extends CollectingJobState<AuditResult> {
  constructor() {
    super({
      groupsOf: (result) => [
        [`type:${result.art_type}`, ASSET_LABELS[result.art_type]],
        [`status:${result.status}`, AUDIT_STATUS_LABELS[result.status]],
        ...(result.server_id == null ? [] : [serverGroup(result.server_id, result.server)]),
      ],
      groupOrder: [
        ...Object.keys(ASSET_LABELS).map((type) => `type:${type}`),
        ...Object.keys(AUDIT_STATUS_LABELS).map((status) => `status:${status}`),
      ],
      actionable: fixable,
    });
  }
}

export const auditState = new AuditState();
