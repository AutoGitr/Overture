<script lang="ts">
  import X from "@lucide/svelte/icons/x";
  import type { StatusTone } from "../../utils/sidebar/sidebarShared";

  let {
    icon: Icon,
    label,
    active = false,
    focusable,
    status = null,
    note = null,
    onselect,
    clearLabel = `Clear ${label.toLowerCase()}`,
    onclear = null,
    clearDisabled = false,
  }: {
    /** Any Lucide icon. */
    icon: typeof X;
    label: string;
    active?: boolean;
    /** Whether keyboard Tab stops on this tab; defaults to `active`. */
    focusable?: boolean;
    /** The section's asset status, in the sidebar's tones; null shows none. */
    status?: StatusTone | null;
    /** Why the status is what it is, shown on hover; null says nothing more. */
    note?: string | null;
    /** Opens the section; without it the tab only names the panel shown. */
    onselect?: () => void;
    clearLabel?: string;
    /** Removes the section's assets; null while there is nothing to remove. */
    onclear?: (() => void) | null;
    clearDisabled?: boolean;
  } = $props();
</script>

<!-- The icon carries the status. With something to clear, a button over the
     icon clears it: a pointer that hovers sees it turn into a cross, and on a
     touch screen only the open tab's icon clears, so a tap elsewhere opens. -->
<div class={["tab-item status-tab", { active }]} role="presentation" title={note ?? undefined}>
  {#if onselect}
    <button
      type="button"
      class="status-tab-label"
      role="tab"
      aria-selected={active}
      tabindex={(focusable ?? active) ? 0 : -1}
      onclick={onselect}
    >
      {@render content()}
    </button>
  {:else}
    <span class="status-tab-label" role="tab" aria-selected={active}>
      {@render content()}
    </span>
  {/if}
  {#if onclear}
    <button
      type="button"
      class="status-tab-clear"
      title={clearLabel}
      aria-label={clearLabel}
      disabled={clearDisabled}
      onclick={onclear}
    >
      <X size={16} />
    </button>
  {/if}
</div>

{#snippet content()}
  <Icon size={16} class="status-icon" data-status={status} />
  <span>{label}</span>
{/snippet}

<style>
  .status-tab {
    position: relative;
    align-items: stretch;
    gap: 0;
    padding: 0;
  }

  .status-tab-label {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 0 var(--space-3);
  }

  .status-tab :global(.status-icon) {
    color: var(--tone, currentColor);
  }

  /* Covers the icon and the gap after it, the cross where the icon is. */
  .status-tab-clear {
    position: absolute;
    inset-block: 0;
    inset-inline-start: 0;
    display: flex;
    align-items: center;
    padding: 0 var(--space-2) 0 var(--space-3);
    color: var(--danger);

    & :global(svg) {
      visibility: hidden;
    }

    &:disabled {
      cursor: not-allowed;
    }
  }

  .status-tab-clear:focus-visible :global(svg) {
    visibility: visible;
  }

  .status-tab:has(.status-tab-clear:focus-visible) :global(.status-icon) {
    visibility: hidden;
  }

  @media (hover: hover) {
    .status-tab-clear:hover:not(:disabled) :global(svg) {
      visibility: visible;
    }

    .status-tab:has(.status-tab-clear:hover:not(:disabled)) :global(.status-icon) {
      visibility: hidden;
    }
  }

  @media (hover: none) {
    .status-tab:not(.active) .status-tab-clear {
      display: none;
    }
  }

  span.status-tab-label {
    cursor: default;
  }
</style>
