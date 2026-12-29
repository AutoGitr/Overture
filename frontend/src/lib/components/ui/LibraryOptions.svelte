<script lang="ts">
  import { librariesByServer } from "../../features/libraries.svelte";
  import { errorMessage } from "../../utils/errors";
  import Checklist from "./Checklist.svelte";

  let {
    libraries,
    selected,
    onchange,
    query,
    emptyMessage,
  }: {
    libraries: readonly { id: string; title: string; server_id: number; count?: number | null }[];
    selected: readonly string[];
    onchange: (selected: string[]) => void;
    /** The query that reads the libraries, where the list says how it goes. */
    query?: { isPending: boolean; error: unknown; refetch: () => unknown };
    /** What to say when there are none. */
    emptyMessage?: string;
  } = $props();
</script>

{#snippet notice()}
  {#if query?.isPending}
    <span class="hint">Loading libraries...</span>
  {:else if query?.error}
    <p role="alert">{errorMessage(query.error, "Failed to load libraries")}</p>
    <button type="button" class="btn btn-ghost btn-sm" onclick={() => query.refetch()}>Retry</button
    >
  {:else}
    <span class="hint">{emptyMessage}</span>
  {/if}
{/snippet}

<!-- Libraries are grouped by their server, under its badge when there are several. -->
<Checklist
  label="Libraries"
  options={librariesByServer(libraries).flatMap((group) =>
    group.libraries.map((library) => ({
      value: library.id,
      label: library.title,
      count: library.count,
      group: group.label || undefined,
      serverId: group.label ? group.server.id : undefined,
    })),
  )}
  {selected}
  {onchange}
  notice={query?.isPending || query?.error || (emptyMessage && libraries.length === 0)
    ? notice
    : undefined}
/>
