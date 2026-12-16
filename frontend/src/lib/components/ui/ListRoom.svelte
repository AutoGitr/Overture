<script lang="ts">
  import type { Snippet } from "svelte";
  import type { HTMLAttributes } from "svelte/elements";

  let {
    rows,
    rowHeight,
    leastRows,
    framed = false,
    children,
    ...attributes
  }: HTMLAttributes<HTMLDivElement> & {
    /** Rows the list holds, whose height the room asks for. */
    rows: number;
    rowHeight: number;
    /** Rows the room keeps when the popup gives it less than it asks for. */
    leastRows: number;
    /** Inset on the page's ground in a bordered box, as a log is. */
    framed?: boolean;
    /** The list, and the notes shown in its place, sharing the room. */
    children: Snippet;
  } = $props();
</script>

<!-- One row of a job panel's grid: the strut below is the height it asks
     for, and the grid gives it what the screen allows, down to `leastRows`.
     What it holds is clipped to that, so the strut never makes the popup
     scroll. -->
<div
  {...attributes}
  class={["list-room", { framed }]}
  style:--rows-height="{rows * rowHeight}px"
  style:--least-height="{Math.min(rows, leastRows) * rowHeight}px"
>
  {@render children()}
</div>

<style>
  .list-room {
    position: relative;
    display: grid;
    grid-template: minmax(0, 1fr) / minmax(0, 1fr);
    box-sizing: content-box;
    min-height: var(--least-height);
    overflow: clip;
  }

  .list-room::before {
    content: "";
    grid-area: 1 / 1;
    height: var(--rows-height);
  }

  .list-room > :global(*) {
    grid-area: 1 / 1;
  }

  .framed {
    padding: var(--space-2) var(--space-3);
    background: var(--bg-root);
    border: var(--border-subtle);
    border-radius: var(--radius-md);
  }
</style>
