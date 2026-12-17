<script lang="ts">
  import type { Snippet } from "svelte";
  import type {
    MediaItemRead,
    MediaItemSummary,
    TmdbItemPreview,
  } from "../../../generated/rest/types.gen";
  import type { CatalogContext } from "../../features/catalogDraft";
  import { goToCatalogEntry, goToItemView, type ItemView } from "../../router/routes";
  import DetailEmpty from "./DetailEmpty.svelte";
  import SubjectDetail from "./SubjectDetail.svelte";

  let {
    item = null,
    summary = null,
    preview = null,
    catalog = null,
    members,
    emptyMessage,
    view = { mode: "art", artSubTab: "poster", drillSeasonNum: null },
  }: {
    item?: MediaItemRead | null;
    summary?: MediaItemSummary | null;
    /** A TMDB title open before its first selection stores it as an item. */
    preview?: TmdbItemPreview | null;
    catalog?: CatalogContext | null;
    members?: Snippet;
    emptyMessage?: string;
    view?: ItemView;
  } = $props();

  let artTarget = $derived(item ?? summary);
  let title = $derived(artTarget ?? preview);
</script>

{#if catalog}
  <SubjectDetail
    subject={catalog.entry}
    onview={(next) => goToCatalogEntry(catalog.target, next)}
    {catalog}
    {members}
    {view}
  />
{:else if title}
  <SubjectDetail
    subject={title}
    onview={(next) => goToItemView(title, next)}
    {item}
    {artTarget}
    {preview}
    {view}
  />
{:else}
  <DetailEmpty message={emptyMessage} />
{/if}
