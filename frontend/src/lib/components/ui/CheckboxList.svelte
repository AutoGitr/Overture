<script module lang="ts">
  /** One choice a list of checkboxes offers. */
  export type CheckOption<T extends string = string> = {
    value: T;
    label: string;
    count?: number | null;
    /** Shows its state but cannot be toggled; `title` says why. */
    disabled?: boolean;
    title?: string;
  };
</script>

<script lang="ts" generics="T extends string">
  let {
    options,
    selected,
    ontoggle,
  }: {
    options: readonly CheckOption<T>[];
    selected: readonly string[];
    ontoggle: (value: T) => void;
  } = $props();
  let selectedSet = $derived<ReadonlySet<string>>(new Set(selected));
</script>

<div class="list">
  {#each options as option (option.value)}
    <span class="option">
      <label class="checkbox-group" title={option.title}>
        <input
          type="checkbox"
          checked={selectedSet.has(option.value)}
          disabled={option.disabled}
          onchange={() => ontoggle(option.value)}
        />
        <span class="label">{option.label}</span>
      </label>
      {#if option.count != null}
        <span class="count">{option.count}</span>
      {/if}
    </span>
  {/each}
</div>

<style>
  /* Each option is as wide as its label, so short ones sit close and the row
     wraps only when it is full. */
  .list {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2) var(--space-5);
  }

  .option {
    display: inline-flex;
    align-items: baseline;
    gap: var(--space-2);
    min-width: 0;
  }

  .label {
    min-width: 0;
    overflow-wrap: anywhere;
    color: var(--text-secondary);
  }

  .count {
    font-size: var(--text-xs);
    color: var(--text-tertiary);
    font-family: var(--font-mono);
  }
</style>
