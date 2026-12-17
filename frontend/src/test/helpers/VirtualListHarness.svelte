<script lang="ts">
  import VirtualList from "../../lib/components/ui/VirtualList.svelte";

  let {
    itemCount,
    scrollOffset = 0,
    followEnd = false,
  }: {
    itemCount: number;
    scrollOffset?: number;
    followEnd?: boolean;
  } = $props();
</script>

<div style:height="148px">
  <VirtualList
    width={300}
    rows={Array.from({ length: itemCount }, (_, position) => position)}
    itemSize={74}
    {scrollOffset}
    {followEnd}
  >
    {#snippet row(index: number, _index: number, style: string)}
      <div {style}>Row {index}</div>
    {/snippet}
  </VirtualList>
</div>
