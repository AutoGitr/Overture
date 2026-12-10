<script lang="ts">
  import { onMount } from "svelte";
  import { notificationState, type ToastLayer } from "../stores/notificationState.svelte";
  import Toast from "./Toast.svelte";

  /**
   * `window`: the app root's, pinned to the window's corner. `page` and
   * `popup`: in flow above that surface's buttons, so it takes room from
   * what scrolls instead of covering them. Only one region renders at a time.
   */
  let { layer }: { layer: ToastLayer } = $props();

  const id = Symbol("toast-region");
  onMount(() => notificationState.host(id, layer));
  let active = $derived(notificationState.activeHost === id);
</script>

{#if active && (notificationState.pinned.length > 0 || notificationState.toasts.length > 0)}
  <section class={["toast-region", layer]} aria-label="Notifications">
    {#each notificationState.pinned as content (content)}
      {@render content()}
    {/each}
    {#each notificationState.toasts as toast (toast.id)}
      <Toast {toast} />
    {/each}
  </section>
{/if}

<style>
  .toast-region {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    overflow-y: auto;
    text-align: left;
    pointer-events: none;
  }

  .toast-region.window {
    position: fixed;
    right: calc(var(--space-4) + var(--safe-area-right));
    bottom: calc(var(--space-4) + var(--safe-area-bottom));
    z-index: var(--z-toast);
    width: min(400px, calc(100vw - var(--space-8)));
    max-height: calc(100dvh - var(--space-8));
  }

  /* Right-aligned over the buttons, the primary one in the corner; the
     surface pads it to line up with them. Its toasts sit in flow, not
     floating, so they cast no shadow for the scrolling region to cut off. */
  .toast-region:not(.window) {
    --notice-shadow: none;
    width: min(400px, 100%);
    padding: var(--toast-region-padding, 0);
    max-height: 40dvh;
    margin-inline-start: auto;
  }

  @media (max-width: 768px), (max-height: 500px) and (pointer: coarse) {
    .toast-region.window {
      left: calc(var(--space-2) + var(--safe-area-left));
      right: calc(var(--space-2) + var(--safe-area-right));
      bottom: calc(var(--space-2) + var(--safe-area-bottom));
      width: auto;
    }

    .toast-region:not(.window) {
      width: 100%;
    }
  }
</style>
