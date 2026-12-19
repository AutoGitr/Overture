<script lang="ts">
  let {
    title,
    count,
    matched = false,
  }: {
    title: string;
    /** How many images it heads, when that is known. */
    count?: number;
    matched?: boolean;
  } = $props();
</script>

<div class="heading">
  <h3>{title}</h3>
  {#if count !== undefined}
    <span class={["badge", matched ? "badge-success" : "badge-muted"]}>{count}</span>
  {/if}
</div>

<style>
  .heading {
    display: flex;
    align-items: center;
    gap: var(--space-2);
  }

  h3 {
    font-size: var(--text-xs);
    font-weight: 600;
    letter-spacing: 0.08em;
    color: var(--text-tertiary);
    text-transform: uppercase;
  }
</style>
