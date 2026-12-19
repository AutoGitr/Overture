<script lang="ts" module>
  import type {
    ArtCandidate,
    ArtSetPiece,
    ArtSetResponse,
    ArtSetSlot,
    ArtSetSummary,
  } from "../../../generated/rest/types.gen";

  /** A Set, what is read of it so far, and those of its images to show. */
  export type ShownArtSet = {
    key: string;
    row: ArtSetSummary;
    query: {
      data: ArtSetResponse | undefined;
      error: unknown;
      isError: boolean;
      isFetching: boolean;
      refetch: () => Promise<unknown>;
    };
    pieces: ArtSetPiece[];
    /** How many of its images are for what the library does not have. */
    absent: number;
  };
</script>

<script lang="ts">
  import { createMutation } from "@tanstack/svelte-query";
  import { SvelteSet } from "svelte/reactivity";
  import {
    applyArtSetMutation,
    applyCollectionArtSetMutation,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import { ASSET_LABELS } from "../../../generated/settings";
  import { invalidateArtSets } from "../../rest/cache";
  import { createNotifier } from "../../stores/notificationState.svelte";
  import { SET_GAP, SET_PADDING, aspectOf, type PlacedSet } from "../../utils/artwork/setLayout";
  import { errorMessage } from "../../utils/errors";
  import { buildMediuxSetUrl } from "../../utils/externalLinks";
  import { countOf } from "../../utils/plural";
  import { present } from "../../utils/present";
  import DataStatus from "../ui/DataStatus.svelte";
  import FallbackImage from "../ui/FallbackImage.svelte";
  import PendingButton from "../ui/PendingButton.svelte";
  import SelectAll from "../ui/SelectAll.svelte";

  /** One Mediux Set: its images for the library, and applying those chosen. */
  let {
    owner,
    open,
    placed,
    onnear,
  }: {
    /** The title or the collection the Set is opened from. */
    owner: { kind: "item" | "collection"; id: number };
    /** The slot open for a choice, and how one is saved in it. */
    open: { slot: ArtSetSlot; save: (art: ArtCandidate) => Promise<boolean> };
    placed: PlacedSet<ShownArtSet>;
    /** Called as the Set nears the view, which is when it is to be read. */
    onnear: () => void;
  } = $props();

  const titleId = $props.id();
  let row = $derived(placed.set.row);
  let query = $derived(placed.set.query);
  let pieces = $derived(placed.set.pieces);

  let facts = $derived(
    [
      `by ${row.creator}`,
      row.language,
      `${row.downloads.toLocaleString()} ${row.downloads === 1 ? "download" : "downloads"}`,
      // Images with no title, season or collection here to go to.
      placed.set.absent > 0 && `${placed.set.absent} more not in your library`,
    ]
      .filter(Boolean)
      .join(" | "),
  );

  function watchNear(node: Element) {
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.every((entry) => !entry.isIntersecting)) return;
        onnear();
        observer.disconnect();
      },
      { scrollMargin: "400px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }

  const keyOf = (slot: ArtSetSlot) =>
    [slot.art_type, slot.collection_id, slot.item_id, slot.season_id, slot.tmdb_id].join("-");
  const leftOut = new SvelteSet<string>();
  let unused = $derived(pieces.filter((piece) => !piece.selected));
  // With one image there is nothing to choose between.
  let choosable = $derived(unused.length > 1);
  let chosen = $derived(
    choosable ? unused.filter(({ slot }) => !leftOut.has(keyOf(slot))) : unused,
  );

  function toggle(slot: ArtSetSlot) {
    const key = keyOf(slot);
    if (!leftOut.delete(key)) leftOut.add(key);
  }

  function chooseAll(all: boolean) {
    leftOut.clear();
    if (!all) for (const { slot } of unused) leftOut.add(keyOf(slot));
  }

  const applyToItem = createMutation(() => applyArtSetMutation());
  const applyToCollection = createMutation(() => applyCollectionArtSetMutation());
  let applying = $state(false);
  const feedback = createNotifier();

  async function apply() {
    applying = true;
    const [first] = chosen;
    // The open slot's image alone is a choice like any other there.
    if (chosen.length === 1 && first && keyOf(first.slot) === keyOf(open.slot)) {
      await open.save(first.art);
    } else await applyChosen();
    // Which images are in use; the art itself arrives as it is announced.
    await invalidateArtSets();
    applying = false;
  }

  async function applyChosen() {
    feedback.clear();
    const { kind, set_id } = row;
    const body = { slots: chosen.map((piece) => piece.slot) };
    try {
      const { applied, errors } =
        owner.kind === "item"
          ? await applyToItem.mutateAsync({ path: { item_id: owner.id, kind, set_id }, body })
          : await applyToCollection.mutateAsync({
              path: { collection_id: owner.id, set_id },
              body,
            });
      const done = `Applied ${countOf(applied, "image")} by ${row.creator}.`;
      if (errors.length > 0) feedback.error(`${done} ${errors.join(" ")}`);
      else feedback.success(done);
    } catch (error) {
      feedback.error(errorMessage(error, "Could not apply the Set"));
    }
  }
</script>

<section
  aria-labelledby={titleId}
  style:width="{placed.width}px"
  style:padding="{SET_PADDING - 1}px"
  {@attach watchNear}
>
  <header>
    <h3 id={titleId} title={row.title}>
      <a href={buildMediuxSetUrl(row.set_id)} target="_blank" rel="noopener noreferrer"
        >{row.title}</a
      >
    </h3>
    {#if unused.length > 0}
      <div class="actions">
        {#if choosable}
          <SelectAll
            checked={chosen.length === unused.length}
            indeterminate={chosen.length > 0 && chosen.length < unused.length}
            noun="images of {row.title}"
            disabled={applying}
            ontoggle={chooseAll}
          />
        {/if}
        <PendingButton
          class="btn btn-primary btn-sm"
          pending={applying}
          pendingLabel="Applying..."
          disabled={chosen.length === 0}
          onclick={apply}>Apply</PendingButton
        >
      </div>
    {/if}
    <span class="facts" title={facts}>{facts}</span>
  </header>
  <DataStatus
    label={row.title}
    error={query.error}
    loading={query.isFetching}
    hasData={query.data !== undefined}
    onretry={async () => query.refetch()}
  />
  {#if query.data}
    <div class="images" style:gap="{SET_GAP}px">
      {#each pieces as piece, index (keyOf(piece.slot))}
        {@render image(piece, present(placed.imageWidths[index], "The image's width"))}
      {/each}
    </div>
  {:else if !query.isError}
    <!-- As tall as a row of posters, so Sets further down stay out of view until read. -->
    <p class="text-muted waiting">Loading images...</p>
  {/if}
</section>

{#snippet image(piece: ArtSetPiece, width: number)}
  {const label = $derived(`${piece.target} ${ASSET_LABELS[piece.slot.art_type].toLowerCase()}`)}
  {const out = $derived(choosable && !piece.selected && leftOut.has(keyOf(piece.slot)))}
  <!-- Narrower than its place and grown into it, as browsers round widths each their
       own way and the last image of a row would otherwise not always fit. -->
  <button
    type="button"
    class={["image", { out }]}
    aria-label={choosable || piece.selected ? label : `Use ${label}`}
    aria-pressed={choosable && !piece.selected ? !out : undefined}
    title={label}
    disabled={piece.selected || applying}
    style:flex="{aspectOf(piece)} 1 {width - 2}px"
    style:aspect-ratio={aspectOf(piece)}
    onclick={async () => (choosable ? toggle(piece.slot) : apply())}
  >
    <FallbackImage src={piece.art.preview_url} fallbackSrc={piece.art.url} alt="">
      {#snippet placeholder()}<span class="text-muted">No preview</span>{/snippet}
    </FallbackImage>
    <span class="badges">
      {#if piece.selected}<span class="badge badge-success">In use</span>{/if}
      {#if !piece.in_library}<span class="badge badge-muted">Not in library</span>{/if}
    </span>
  </button>
{/snippet}

<style>
  section {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
    background: var(--bg-secondary);
  }

  /* As tall in every Set, so those that share a row end together. */
  header {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    column-gap: var(--space-3);
  }

  h3,
  .facts {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  h3 {
    font-size: var(--text-base);
    font-weight: 600;
  }

  .actions {
    display: flex;
    align-items: center;
    gap: var(--space-3);
  }

  .facts {
    grid-column: 1 / -1;
    font-size: var(--text-xs);
    color: var(--text-secondary);
  }

  .waiting {
    min-height: 300px;
  }

  .images {
    display: flex;
    flex-wrap: wrap;
    align-items: flex-start;
  }

  .image {
    position: relative;
    display: flex;
    align-items: center;
    justify-content: center;
    min-width: 0;
    padding: 0;
    overflow: hidden;
    border-radius: var(--radius-md);
    background: var(--bg-tertiary);
  }

  .out {
    opacity: 0.35;
  }

  .badges {
    position: absolute;
    inset: auto var(--space-1) var(--space-1);
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-1);
  }

  /* Read against any art, in both modes. */
  .badges .badge {
    color: oklch(100% 0 0);
    background: var(--image-scrim);
  }
</style>
