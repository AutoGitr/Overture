<script lang="ts">
  import type { ArtType, ServerAsset } from "../../../generated/rest/types.gen";
  import { ASSET_LABELS, ITEM_ART_TYPES, SEASON_ART_TYPES } from "../../../generated/settings";
  import { SEASON_ONLY } from "../../utils/artTypes";

  let {
    selected,
    enabled,
    hasShows,
    offersSeasons = true,
    ontoggle,
  }: {
    selected: readonly ServerAsset[];
    /** Whether anything the types apply to is chosen. */
    enabled: boolean;
    /** Whether shows are among what is chosen, which alone have season art. */
    hasShows: boolean;
    /** Whether season art is listed at all. */
    offersSeasons?: boolean;
    ontoggle: (type: ArtType) => void;
  } = $props();
</script>

{#snippet option(artType: ArtType, available: boolean, reason?: string)}
  <label class="checkbox-group" title={available ? undefined : reason}>
    <input
      type="checkbox"
      checked={available && selected.includes(artType)}
      disabled={!available}
      onchange={() => ontoggle(artType)}
    />
    <span>{ASSET_LABELS[artType]}</span>
  </label>
{/snippet}

<div class="filter-options">
  {#each ITEM_ART_TYPES as artType (artType)}
    {@render option(artType, enabled)}
  {/each}
  {#if offersSeasons}
    {#each SEASON_ART_TYPES as artType (artType)}
      {@render option(artType, enabled && hasShows, SEASON_ONLY)}
    {/each}
  {/if}
</div>
