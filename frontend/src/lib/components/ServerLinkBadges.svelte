<script lang="ts">
  import Server from "@lucide/svelte/icons/server";
  import type { ServerLink } from "../rest/queries";
  import { settingsState } from "../stores/settingsState.svelte";
  import IdBadge from "./IdBadge.svelte";

  /** The copies on media servers other than the lead, whose poster opens its own. */
  let { links }: { links: ServerLink[] } = $props();
</script>

{#each links as link (link.serverId)}
  {@const server = settingsState.server(link.serverId)}
  <IdBadge href={link.href} title={`Open in ${server?.title ?? "the media server"}`}>
    <span class="server-icon" data-server={server?.type}><Server size={28} aria-hidden="true" /></span>
  </IdBadge>
{/each}

<style>
  .server-icon {
    display: inline-flex;
    color: var(--server-colour, var(--text-secondary));
  }
</style>
