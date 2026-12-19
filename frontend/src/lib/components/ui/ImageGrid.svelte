<script lang="ts">
  import type { Snippet } from "svelte";
  import GridHeading from "./GridHeading.svelte";
  import type { ArtType } from "../../../generated/rest/types.gen";

  let {
    artType = "poster",
    title,
    count,
    matched = false,
    action,
    children,
  }: {
    artType?: ArtType;
    matched?: boolean;
    children: Snippet;
  } & (
    | { title: string; count: number; /** A control beside the title. */ action?: Snippet }
    | { title?: never; count?: never; action?: never }
  ) = $props();
</script>

<div class="grid-section">
  {#if title}
    <GridHeading {title} {count} {matched} {action} />
  {/if}
  <div class="image-grid aspect-{artType}">
    {@render children()}
  </div>
</div>

<style>
  .grid-section {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }
  .image-grid {
    display: grid;
    gap: var(--space-3);
    align-items: start;
  }

  .aspect-poster,
  .aspect-season_poster {
    --art-aspect: 2 / 3;
    grid-template-columns: repeat(auto-fill, var(--art-poster-width));

    @container detail-panel (max-width: 480px) {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  .aspect-background {
    --art-aspect: 16 / 9;
    grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));

    @container detail-panel (max-width: 480px) {
      grid-template-columns: 1fr;
    }
  }
</style>
