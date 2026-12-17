<script lang="ts">
  import type { MediaItemSummary, TmdbItemResult } from "../../../generated/rest/types.gen";
  import { itemArtDisplayUrl, remotePosterUrl } from "../../rest/artDisplay";
  import { goToCatalogEntry, goToItem } from "../../router/routes";
  import { MEDIA_ICONS } from "../../utils/mediaIcons";
  import PosterCard from "../detail/PosterCard.svelte";
  import ImageGrid from "../ui/ImageGrid.svelte";

  /** What a catalog collection holds: its titles in the library, and TMDB's others. */
  let { members }: { members: (MediaItemSummary | TmdbItemResult)[] } = $props();

  function open(member: MediaItemSummary | TmdbItemResult) {
    const { title, media_type } = member;
    if ("catalog_entry_key" in member && member.catalog_entry_key) {
      goToCatalogEntry({ media_type, entry_key: member.catalog_entry_key });
      return;
    }
    if ("id" in member) void goToItem(member);
    else if (member.existing_item_id) {
      void goToItem({ id: member.existing_item_id, title, media_type });
    } else void goToItem({ tmdb_id: member.tmdb_id, title, media_type });
  }
</script>

<section aria-label="Collection members">
  <ImageGrid title="Members" count={members.length}>
    {#if members.length === 0}<p class="text-muted">No members found.</p>{/if}
    {#each members as member ("id" in member ? member.id : member.tmdb_id)}
      <PosterCard
        title="{member.title}{member.year ? ` (${member.year})` : ''}"
        icon={MEDIA_ICONS[member.media_type]}
        src={"id" in member ? itemArtDisplayUrl(member, "poster") : remotePosterUrl(member)}
        onselect={() => open(member)}
        meta={"id" in member || member.existing_item_id ? "In library" : null}
      />
    {/each}
  </ImageGrid>
</section>
