<script lang="ts">
  import Check from "@lucide/svelte/icons/check";
  import { createMutation, createQuery } from "@tanstack/svelte-query";
  import { SvelteSet } from "svelte/reactivity";
  import {
    applyArtSetMutation,
    applyCollectionArtSetMutation,
    getArtSetOptions,
    getCollectionArtSetOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type { ArtSetPiece, ArtSetSummary, ArtType } from "../../../generated/rest/types.gen";
  import { ASSET_LABELS } from "../../../generated/settings";
  import { invalidateArtSets } from "../../rest/cache";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { errorMessage } from "../../utils/errors";
  import { buildMediuxSetUrl } from "../../utils/externalLinks";
  import { countOf } from "../../utils/plural";
  import DataStatus from "../ui/DataStatus.svelte";
  import FallbackImage from "../ui/FallbackImage.svelte";
  import PendingButton from "../ui/PendingButton.svelte";

  /** One Mediux Set: its images for the library, and applying those chosen. */
  let {
    owner,
    row,
    artTypes,
    onlyItem,
    outsideLibrary,
  }: {
    /** The title or the collection the Set is opened from. */
    owner: { kind: "item" | "collection"; id: number };
    row: ArtSetSummary;
    /** The kinds of art to show and apply. */
    artTypes: readonly ArtType[];
    /** The only title to show and apply art for; all of them when null. */
    onlyItem: number | null;
    /** Whether to include titles that are not in the library. */
    outsideLibrary: boolean;
  } = $props();

  const titleId = $props.id();
  let forItem = $derived(owner.kind === "item");

  // A title can have dozens of Sets, so each is read as it nears the view.
  let near = $state(false);
  function watchNear(node: Element) {
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.every((entry) => !entry.isIntersecting)) return;
        near = true;
        observer.disconnect();
      },
      { scrollMargin: "400px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }

  const itemSetQuery = createQuery(() => ({
    ...getArtSetOptions({ path: { item_id: owner.id, kind: row.kind, set_id: row.set_id } }),
    enabled: near && forItem,
  }));
  const collectionSetQuery = createQuery(() => ({
    ...getCollectionArtSetOptions({ path: { collection_id: owner.id, set_id: row.set_id } }),
    enabled: near && !forItem,
  }));
  let setQuery = $derived(forItem ? itemSetQuery : collectionSetQuery);

  const keyOf = ({ slot }: ArtSetPiece) =>
    [slot.art_type, slot.collection_id, slot.item_id, slot.season_id, slot.tmdb_id].join("-");
  let wanted = $derived(
    (setQuery.data?.pieces ?? []).filter(
      ({ slot }) =>
        artTypes.includes(slot.art_type) && (onlyItem === null || slot.item_id === onlyItem),
    ),
  );
  let pieces = $derived(wanted.filter((piece) => outsideLibrary || piece.in_library));
  const leftOut = new SvelteSet<string>();
  let open = $derived(pieces.filter((piece) => !piece.selected));
  let chosen = $derived(open.filter((piece) => !leftOut.has(keyOf(piece))));

  function toggle(piece: ArtSetPiece) {
    const key = keyOf(piece);
    if (!leftOut.delete(key)) leftOut.add(key);
  }

  function toggleAll() {
    const leave = chosen.length > 0;
    for (const piece of open) {
      const key = keyOf(piece);
      if (leave) leftOut.add(key);
      else leftOut.delete(key);
    }
  }

  const applyToItem = createMutation(() => applyArtSetMutation());
  const applyToCollection = createMutation(() => applyCollectionArtSetMutation());
  let applying = $derived(applyToItem.isPending || applyToCollection.isPending);
  const feedback = createNotifier();

  async function apply() {
    feedback.clear();
    const { kind, set_id } = row;
    const body = { slots: chosen.map((piece) => piece.slot) };
    try {
      const { applied, errors } = forItem
        ? await applyToItem.mutateAsync({ path: { item_id: owner.id, kind, set_id }, body })
        : await applyToCollection.mutateAsync({ path: { collection_id: owner.id, set_id }, body });
      const done = `Applied ${countOf(applied, "image")} by ${row.creator}.`;
      if (errors.length > 0) feedback.error(`${done} ${errors.join(" ")}`);
      else feedback.success(done);
    } catch (error) {
      feedback.error(errorMessage(error, "Could not apply the Set"));
    } finally {
      // Which images are selected; the art itself arrives as it is announced.
      await invalidateArtSets();
    }
  }
</script>

<section aria-labelledby={titleId} {@attach watchNear}>
  <header>
    <div class="about">
      <h3 id={titleId}>
        <a href={buildMediuxSetUrl(row.set_id)} target="_blank" rel="noopener noreferrer"
          >{row.title}</a
        >
      </h3>
      <span class="facts">
        by {row.creator}{row.language ? ` | ${row.language}` : ""} | {row.downloads.toLocaleString()}
        downloads
      </span>
    </div>
    {#if open.length > 0}
      <div class="actions">
        <button type="button" class="btn btn-ghost btn-sm" disabled={applying} onclick={toggleAll}
          >{chosen.length > 0 ? "Leave all out" : "Choose all"}</button
        >
        <PendingButton
          class="btn btn-primary btn-sm"
          pending={applying}
          pendingLabel="Applying..."
          disabled={chosen.length === 0}
          onclick={apply}>Apply {countOf(chosen.length, "image")}</PendingButton
        >
      </div>
    {/if}
  </header>
  <DataStatus
    label={row.title}
    error={setQuery.error}
    loading={setQuery.isFetching}
    hasData={setQuery.data !== undefined}
    onretry={async () => setQuery.refetch()}
  />
  {#if setQuery.data}
    {#if pieces.length === 0}
      <p class="text-muted">
        Nothing to show. The ticks above, or your artwork settings, may leave out its images.
      </p>
    {/if}
    <div class="images">
      {#each pieces as piece (keyOf(piece))}
        {@render image(piece)}
      {/each}
    </div>
    <!-- Images with no title, season or collection here to go to. -->
    {const absent = $derived(wanted.length - pieces.length + setQuery.data.absent)}
    {#if absent > 0 && onlyItem === null}
      <p class="text-muted">
        {countOf(absent, "more image")} for what your library does not have.
      </p>
    {/if}
  {:else if !setQuery.isError}
    <!-- As tall as a row of posters, so Sets further down stay out of view until read. -->
    <p class="text-muted waiting">Loading images...</p>
  {/if}
</section>

{#snippet image(piece: ArtSetPiece)}
  {const kept = $derived(piece.selected || !leftOut.has(keyOf(piece)))}
  <button
    type="button"
    class={["piece", { out: !kept, wide: piece.slot.art_type === "background" }]}
    aria-pressed={kept}
    disabled={piece.selected || applying}
    onclick={() => toggle(piece)}
  >
    <span
      class="image"
      style:aspect-ratio={piece.art.width && piece.art.height
        ? `${piece.art.width} / ${piece.art.height}`
        : null}
    >
      <FallbackImage src={piece.art.preview_url} fallbackSrc={piece.art.url} alt="">
        {#snippet placeholder()}<span class="text-muted">No preview</span>{/snippet}
      </FallbackImage>
      {#if kept && !piece.selected}
        <span class="tick"><Check size={14} /></span>
      {/if}
    </span>
    <span class="caption">
      <span>{piece.target} {ASSET_LABELS[piece.slot.art_type].toLowerCase()}</span>
      {#if piece.selected}<span class="badge badge-success">Selected</span>{/if}
      {#if !piece.in_library}<span class="badge badge-muted">Not in library</span>{/if}
    </span>
  </button>
{/snippet}

<style>
  /* At most half a row, so two Sets can always be compared; their posters are
     just small enough for one beside its background to fit that on a wide screen. */
  section {
    --art-poster-width: 190px;

    display: flex;
    flex-direction: column;
    gap: var(--space-3);
    min-width: min(100%, 360px);
    max-width: calc(50% - var(--space-4) / 2);
    padding: var(--space-3);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
    background: var(--bg-secondary);
  }

  section:only-child {
    max-width: 100%;
  }

  @container detail-panel (max-width: 800px) {
    section {
      max-width: 100%;
    }
  }

  /* The images alone decide how wide the Set is. */
  header,
  p {
    contain: inline-size;
  }

  header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-2);
  }

  .about {
    flex: 1 1 160px;
    min-width: 0;
    overflow-wrap: anywhere;
  }

  .actions {
    display: flex;
    gap: var(--space-2);
  }

  h3 {
    font-size: var(--text-base);
    font-weight: 600;
  }

  .facts,
  .caption {
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .waiting {
    min-height: 300px;
  }

  .images {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-3);
  }

  /* Posters and backgrounds stand equally tall, so a Set reads as one row. */
  .piece {
    --art-aspect: 2 / 3;

    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    width: var(--art-poster-width);
    max-width: 100%;
    padding: 0;
    text-align: left;
    background: none;
  }

  .image {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    aspect-ratio: var(--art-aspect);
    overflow: hidden;
    border-radius: var(--radius-md);
    background: var(--bg-tertiary);
  }

  .wide {
    --art-aspect: 16 / 9;

    width: calc(var(--art-poster-width) * 3 / 2 * 16 / 9);
  }

  @container detail-panel (max-width: 480px) {
    .piece:not(.wide) {
      width: calc(50% - var(--space-3) / 2);
    }
  }

  .out .image {
    opacity: 0.3;
  }

  .tick {
    position: absolute;
    top: var(--space-2);
    right: var(--space-2);
    display: flex;
    padding: 3px;
    border-radius: 50%;
    color: oklch(100% 0 0);
    background: var(--image-scrim);
  }

  .caption {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1) var(--space-2);
    overflow-wrap: anywhere;
  }
</style>
