<script lang="ts">
  import { COLLECTION_POSTER_LABELS } from "../../../generated/settings";
  import type { ArtCandidate } from "../../../generated/rest/types.gen";
  import { candidateSourceLabel } from "../../rest/artDisplay";
  import { distanceBand } from "../../utils/artwork/matchStatus";
  import FallbackImage from "../ui/FallbackImage.svelte";

  let {
    art,
    disabled = false,
    showSource = true,
    onSelect,
  }: {
    art: ArtCandidate;
    disabled?: boolean;
    showSource?: boolean;
    onSelect: (art: ArtCandidate) => void;
  } = $props();

  function formatResolution(w: number | null | undefined, h: number | null | undefined) {
    return w && h ? `${w}x${h}` : null;
  }

  let source = $derived(candidateSourceLabel(art));
  let style = $derived(art.poster_style && COLLECTION_POSTER_LABELS[art.poster_style]);
  let resolution = $derived(formatResolution(art.width, art.height));
  let infoBadge = $derived(
    [showSource && source, art.creator && `by ${art.creator}`, style, resolution]
      .filter(Boolean)
      .join(" | "),
  );
  // The image is decorative, so the button says what it chooses.
  let label = $derived(
    [
      "Use",
      style && `${style.toLowerCase()} poster`,
      "artwork",
      resolution,
      source && `from ${source}`,
      art.creator && `by ${art.creator}`,
    ]
      .filter(Boolean)
      .join(" "),
  );
</script>

<button type="button" {disabled} class="art-card" aria-label={label} onclick={() => onSelect(art)}>
  <div
    class="art-card-image"
    style:aspect-ratio={art.width && art.height ? `${art.width} / ${art.height}` : null}
  >
    <!-- A source may not have made its smaller image yet. -->
    <FallbackImage src={art.preview_url} fallbackSrc={art.url} alt="">
      {#snippet placeholder()}<span class="text-muted">No preview</span>{/snippet}
    </FallbackImage>

    <div class="card-overlays">
      {#if infoBadge}
        <span class="badge badge-muted info-badge">{infoBadge}</span>
      {/if}

      {#if art.perfect_match}
        <span class="badge badge-success">Perfect match</span>
      {:else if art.hamming !== null}
        <span class={["badge", `badge-${distanceBand(art.hamming).tone}`]}>
          d={art.hamming}
        </span>
      {/if}
    </div>
  </div>
</button>

<style>
  .art-card {
    overflow: hidden;
    padding: 0;
    text-align: left;
    width: 100%;
    height: fit-content;
    background: var(--bg-secondary);
    border-radius: var(--radius-md);
    transition:
      transform 0.18s cubic-bezier(0.16, 1, 0.3, 1),
      box-shadow 0.18s ease;
  }

  @media (hover: hover) {
    .art-card:hover:not(:disabled) {
      transform: translateY(-2px);
      box-shadow: var(--shadow-md);
    }
  }

  .art-card:disabled {
    cursor: wait;
    opacity: 0.65;
  }

  /* Sized before the image loads: by its own dimensions when known, else by
     the slot's shape (--art-aspect, set by the grid). */
  .art-card-image {
    position: relative;
    overflow: hidden;
    background: var(--bg-tertiary);
    aspect-ratio: var(--art-aspect, auto);
    min-height: 80px;
    width: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .art-card-image :global(img) {
    object-fit: contain;
    display: block;
  }

  @media (hover: hover) {
    .art-card:hover .card-overlays {
      opacity: 0;
    }
  }

  .card-overlays {
    position: absolute;
    bottom: var(--space-1);
    left: var(--space-1);
    right: var(--space-1);
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    pointer-events: none;
  }

  .card-overlays :global(.badge) {
    background: var(--image-scrim);
    color: oklch(100% 0 0);
    border: none;
    box-shadow: none;
    white-space: nowrap;
    padding: 2px 6px;
    font-weight: 600;
  }

  .card-overlays :global(.info-badge) {
    display: block;
    min-width: 0;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .card-overlays :global(.badge-success) {
    color: var(--success);
  }

  .card-overlays :global(.badge-warning) {
    color: var(--warning);
  }

  .card-overlays :global(.badge-danger) {
    color: var(--danger);
  }
</style>
