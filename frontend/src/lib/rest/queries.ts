import { createQuery } from "@tanstack/svelte-query";
import {
  getSeasonsOptions,
  getServerWebLinksOptions,
} from "../../generated/rest/@tanstack/svelte-query.gen";
import type { MediaItemRead } from "../../generated/rest/types.gen";

/**
 * Observe an item's seasons.
 */
export function createSeasonsQuery(item: () => MediaItemRead | null) {
  return createQuery(() => {
    const current = item();
    return {
      ...getSeasonsOptions({ path: { item_id: current?.id ?? 0 } }),
      enabled: current?.media_type === "show",
    };
  });
}

/** A media server's copy of a title or collection. */
type ServerCopy = { server_id: number; server_item_id: string | null };

/** Where a media server's web app opens one copy. */
export type ServerLink = { serverId: number; href: string };

/**
 * Observe where each media server's web app opens a title's or collection's
 * copies, lead first.
 *
 * A link is the copy's server's template filled in with its ID; there is
 * none without a copy, or until that server answers. Each server opens its
 * first copy, so a server holding several gives one link.
 */
export function createServerLinks(
  kind: "item" | "collection",
  copies: () => readonly ServerCopy[],
) {
  const templates = createQuery(() => getServerWebLinksOptions());
  const all = () => {
    const seen = new Set<number>();
    const found: ServerLink[] = [];
    for (const copy of copies()) {
      if (seen.has(copy.server_id)) continue;
      seen.add(copy.server_id);
      const template = templates.data?.find((each) => each.server_id === copy.server_id)?.[kind];
      const id = copy.server_item_id;
      if (template && id) {
        found.push({
          serverId: copy.server_id,
          href: template.replaceAll("{id}", () => encodeURIComponent(id)),
        });
      }
    }
    return found;
  };
  return {
    /** The lead server's copy, which the poster opens. */
    get lead(): ServerLink | null {
      const first = copies()[0];
      return all().find((link) => link.serverId === first?.server_id) ?? null;
    },
    /** Every other server's copy, each opened from its own badge. */
    get others(): ServerLink[] {
      const lead = copies()[0]?.server_id;
      return all().filter((link) => link.serverId !== lead);
    },
  };
}
