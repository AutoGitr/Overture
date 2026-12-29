<script lang="ts" generics="T extends string">
  import type { UnavailableSources } from "../../features/operations/assetsPopup";
  import { present } from "../../utils/present";
  import GripVertical from "@lucide/svelte/icons/grip-vertical";

  let {
    sourceOrder,
    selectedSources,
    required = [],
    labels,
    unavailable = {},
    ontoggle,
    onmove,
  }: {
    sourceOrder: readonly T[];
    selectedSources: readonly T[];
    /** Always used: each marks a place in the order, which moves but has no switch. */
    required?: readonly T[];
    labels: Readonly<Record<T, string>>;
    /** Why each source that cannot be used now cannot be. */
    unavailable?: UnavailableSources;
    ontoggle: (source: T) => void;
    onmove: (source: T, target: T) => void;
  } = $props();

  let list: HTMLElement;
  /** The source a pointer drags, from where it was pressed. */
  let drag = $state<{ source: T; pointerId: number; startY: number } | null>(null);

  function sourceDisabled(source: T) {
    return unavailable[source] !== undefined;
  }

  function handlePointerDown(source: T, event: PointerEvent & { currentTarget: HTMLElement }) {
    if (event.button !== 0) return;
    drag = { source, pointerId: event.pointerId, startY: event.clientY };
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  /** Move the dragged source onto the row under the pointer, once it has really moved. */
  function handlePointerMove(event: PointerEvent) {
    if (drag?.pointerId !== event.pointerId || Math.abs(event.clientY - drag.startY) < 8) return;
    event.preventDefault();
    const target = sourceOrder.find((_, index) => {
      const { top, bottom } = present(
        list.children[index],
        "The source's row",
      ).getBoundingClientRect();
      return event.clientY >= top && event.clientY <= bottom;
    });
    if (target !== undefined && target !== drag.source && !sourceDisabled(target)) {
      onmove(drag.source, target);
    }
  }

  function handlePointerEnd(event: PointerEvent) {
    if (drag?.pointerId === event.pointerId) drag = null;
  }

  /** Arrow keys on the handle move a source past its enabled neighbour. */
  function handleKeydown(source: T, event: KeyboardEvent) {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    const index = sourceOrder.indexOf(source);
    const ahead =
      event.key === "ArrowUp"
        ? sourceOrder.slice(0, index).toReversed()
        : sourceOrder.slice(index + 1);
    const target = ahead.find((candidate) => !sourceDisabled(candidate));
    if (target !== undefined) onmove(source, target);
  }
</script>

<div class="source-list" role="list" bind:this={list}>
  {#each sourceOrder as source (source)}
    {const disabled = $derived(sourceDisabled(source))}
    <div
      class={[
        "source-row",
        {
          "source-row-disabled": disabled,
          "source-row-dragging": drag?.source === source,
          "source-row-marker": required.includes(source),
        },
      ]}
      role="listitem"
    >
      <button
        type="button"
        class="source-handle-button"
        aria-label="Move {labels[source]}"
        title="Drag, or press the arrow keys, to move"
        {disabled}
        onkeydown={(event) => handleKeydown(source, event)}
        onpointerdown={(event) => handlePointerDown(source, event)}
        onpointermove={handlePointerMove}
        onpointerup={handlePointerEnd}
        onpointercancel={handlePointerEnd}
      >
        <GripVertical size={15} class="source-handle" />
      </button>
      {#if required.includes(source)}
        <span class="source-marker">{labels[source]}</span>
      {:else}
        <label class="checkbox-group source-checkbox">
          <input
            type="checkbox"
            checked={selectedSources.includes(source) && !disabled}
            {disabled}
            onchange={() => ontoggle(source)}
          />
          <span>
            {labels[source]}
            {#if disabled}
              <span class="hint">- {unavailable[source]}</span>
            {/if}
          </span>
        </label>
      {/if}
    </div>
  {/each}
</div>

<style>
  .source-list {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
  }

  .source-row {
    display: flex;
    align-items: center;
    gap: var(--space-2);
    padding: 2px var(--space-2);
    border: var(--border-subtle);
    border-radius: var(--radius-sm);
    background: var(--bg-secondary);
  }

  .source-row-disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }

  .source-row-dragging {
    border-color: oklch(from var(--accent) l c h / 0.45);
    background: var(--bg-tertiary);
  }

  .source-handle-button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 24px;
    height: 24px;
    border-radius: var(--radius-sm);
    color: var(--text-tertiary);
    cursor: grab;
    touch-action: none;
    flex-shrink: 0;
  }

  .source-handle-button:active {
    cursor: grabbing;
  }

  .source-handle-button:disabled {
    cursor: not-allowed;
  }

  .source-handle-button :global(.source-handle) {
    color: var(--text-tertiary);
    flex-shrink: 0;
  }

  .source-checkbox {
    flex: 1;
  }

  /* A place in the order rather than a source: it moves, but has no switch. */
  .source-row-marker {
    border-style: dashed;
  }

  .source-marker {
    flex: 1;
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text-secondary);
  }
</style>
