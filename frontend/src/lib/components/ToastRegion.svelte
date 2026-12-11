<script lang="ts">
  import { onMount } from "svelte";
  import { notificationState, type ToastLayer } from "../stores/notificationState.svelte";
  import Toast from "./Toast.svelte";

  /**
   * Which surface hosts the region; every region sits in the same place. A
   * modal popup makes everything outside it inert, so each popup hosts its
   * own. Only one region renders at a time.
   */
  let { layer }: { layer: ToastLayer } = $props();

  const id = Symbol("toast-region");
  onMount(() => notificationState.host(id, layer));
  let active = $derived(notificationState.activeHost === id);
</script>

{#if active && (notificationState.pinned.length > 0 || notificationState.toasts.length > 0)}
  <section class="toast-region" aria-label="Notifications">
    <div class="toast-stack">
      {#each notificationState.pinned as content (content)}
        {@render content()}
      {/each}
      {#each notificationState.toasts as toast (toast.id)}
        <Toast {toast} />
      {/each}
    </div>
  </section>
{/if}

<style>
  /* One place for every surface: the window's bottom-right corner, above
     the tallest row of buttons along the window's bottom: a full-height
     popup's footer with touch-sized buttons, 12px of margin, 2 × 12px of
     padding, a 44px button and a 1px border. */
  .toast-region {
    --corner: var(--space-4);
    --buttons: 81px;

    position: fixed;
    top: calc(var(--corner) + var(--safe-area-top));
    bottom: calc(var(--buttons) + var(--corner) + var(--safe-area-bottom));
    right: calc(var(--corner) + var(--safe-area-right));
    z-index: var(--z-toast);
    width: min(400px, calc(100vw - 2 * var(--corner)));
    /* A scrolling box clips what lies past it: room for the toasts' shadows,
       outside the corner's insets. */
    box-sizing: content-box;
    padding: var(--shadow-lg-reach);
    margin: calc(-1 * var(--shadow-lg-reach));
    display: flex;
    flex-direction: column;
    overflow-y: auto;
    text-align: left;
    pointer-events: none;
  }

  /* Down at the bottom; an auto margin, unlike flex-end, keeps the top of a
     stack too tall for the window scrollable. */
  .toast-stack {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin-top: auto;
  }

  @media (max-width: 768px), (max-height: 500px) and (pointer: coarse) {
    .toast-region {
      --corner: var(--space-2);

      left: calc(var(--corner) + var(--safe-area-left));
      width: auto;
    }
  }
</style>
