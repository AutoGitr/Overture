<script lang="ts">
  import ArrowLeft from "@lucide/svelte/icons/arrow-left";
  import Settings from "@lucide/svelte/icons/settings";

  let {
    title,
    onback,
    onopen = null,
  }: {
    /** The group whose rows are listed. */
    title: string;
    onback: () => void;
    /** Open the group's own page; without it the heading only names the group. */
    onopen?: (() => void) | null;
  } = $props();
</script>

<button type="button" class="group-back" onclick={onback}
  ><ArrowLeft size={14} />Back to results</button
>
{#if onopen}
  <button
    type="button"
    class="group-heading group-open"
    aria-label="Configure group {title}"
    title="Configure the group"
    onclick={onopen}><span class="truncate">{title}</span><Settings size={14} /></button
  >
{:else}
  <div class="group-heading truncate">{title}</div>
{/if}

<style>
  .group-back,
  .group-heading {
    flex-shrink: 0;
  }
  .group-back {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: var(--space-2) var(--space-3);
    color: var(--accent);
    font-size: var(--text-sm);
    text-align: left;
  }
  @media (hover: hover) {
    .group-back:hover {
      background: var(--bg-hover);
    }
  }
  .group-open {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--space-2);
    width: 100%;
    text-align: left;
  }
  @media (hover: hover) {
    .group-open:hover {
      color: var(--text-primary);
    }
  }
  .group-heading {
    padding: 0 var(--space-3) var(--space-2);
    color: var(--text-secondary);
    font-size: var(--text-sm);
    font-weight: 500;
    border-bottom: var(--border-subtle);
  }
</style>
