import type { CollectionCopyRead } from "../../../generated/rest/types.gen";

/** How a server that is not known to be up to date with a collection stands. */
export type ServerStanding = {
  serverId: number;
  /** Behind what Overture says, rather than only not confirmed to have it. */
  behind: boolean;
  /** Why, a sentence for each of the server's copies. */
  reason: string;
};

/** The servers whose copies are not confirmed to be as Overture says, each once. */
export function serverStandings(copies: readonly CollectionCopyRead[]): ServerStanding[] {
  const unsettled = copies.filter((copy) => copy.state !== "synced");
  return [...Map.groupBy(unsettled, (copy) => copy.server_id)].map(([serverId, held]) => ({
    serverId,
    behind: held.some((copy) => copy.state === "behind"),
    reason: [...new Set(held.flatMap((copy) => copy.reason ?? []))].join(". "),
  }));
}
