<script module lang="ts">
  import { settingsState } from "../../stores/settingsState.svelte";

  /** What a link to a server's copy is titled: by the server, so two of one type differ. */
  export function serverLinkTitle(serverId: number): string {
    return `Open in ${settingsState.server(serverId)?.title ?? "the media server"}`;
  }
</script>

<script lang="ts">
  import embyIcon from "../../../assets/icons/emby.svg";
  import jellyfinIcon from "../../../assets/icons/jellyfin.svg";
  import plexIcon from "../../../assets/icons/plex.svg";
  import type { ServerType } from "../../../generated/rest/types.gen";
  import type { ServerLink } from "../../rest/queries";
  import IdBadge from "../ui/IdBadge.svelte";

  /** The copies on media servers other than the lead, whose poster opens its own. */
  let { links }: { links: ServerLink[] } = $props();

  const LOGOS: Record<ServerType, string> = {
    plex: plexIcon,
    jellyfin: jellyfinIcon,
    emby: embyIcon,
  };
</script>

{#each links as link (link.serverId)}
  {const server = $derived(settingsState.server(link.serverId))}
  {#if server}
    {const title = $derived(serverLinkTitle(link.serverId))}
    <IdBadge href={link.href} {title} icon={LOGOS[server.type]} alt={title} />
  {/if}
{/each}
