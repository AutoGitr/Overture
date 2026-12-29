<script module lang="ts">
  import CheckboxList, { type CheckOption } from "./CheckboxList.svelte";

  export type ChecklistOption<T extends string = string> = CheckOption<T> & {
    /** The heading it is listed under; options sharing one sit together. */
    group?: string;
    /** The media server the group is of, whose badge is its heading. */
    serverId?: number;
  };
</script>

<script lang="ts" generics="T extends string">
  import type { Snippet } from "svelte";
  import { toggleSelectedValue } from "../../utils/popupSelection";
  import SelectAll from "./SelectAll.svelte";
  import ServerBadge from "./ServerBadge.svelte";

  let {
    label,
    options,
    selected,
    onchange,
    allSelected,
    someSelected = selected.length > 0,
    ontoggleall,
    notice,
  }: {
    /** Names the list, on the row its select-all control shares. */
    label: string;
    options: readonly ChecklistOption<T>[];
    /** The chosen values; one no option offers stays chosen until all are cleared. */
    selected: readonly T[];
    onchange: (selected: T[]) => void;
    /** Whether "everything" is chosen, where that is more than every option. */
    allSelected?: boolean;
    /** Whether anything is chosen, here or in a list beside this one. */
    someSelected?: boolean;
    /** Chooses "everything" or nothing, where that is more than every option. */
    ontoggleall?: (checked: boolean) => void;
    /** Shown in place of the options: while loading, after an error, or when there are none. */
    notice?: Snippet;
  } = $props();

  const id = $props.id();
  let groups = $derived([...Map.groupBy(options, (option) => option.serverId ?? option.group)]);
  let everyChecked = $derived(
    allSelected ??
      (options.length > 0 && options.every((option) => selected.includes(option.value))),
  );

  function toggleAll(checked: boolean) {
    if (ontoggleall) ontoggleall(checked);
    else onchange(checked ? [...new Set([...selected, ...options.map(({ value }) => value)])] : []);
  }
</script>

<!-- The list's name and its select-all control share one row, whatever the
     list holds, so choosing everything never takes a line of its own. -->
<div class="checklist" role="group" aria-labelledby="{id}-label">
  <div class="heading-row">
    <span id="{id}-label" class="form-label">{label}</span>
    <SelectAll
      checked={everyChecked}
      indeterminate={!everyChecked && someSelected}
      noun={label.toLowerCase()}
      disabled={!ontoggleall && options.length === 0}
      ontoggle={toggleAll}
    />
  </div>
  {#if notice}
    {@render notice()}
  {:else}
    {#each groups as [key, held] (key)}
      {const group = $derived(held[0]?.group)}
      {const serverId = $derived(held[0]?.serverId)}
      <div class="group" role={group ? "group" : undefined} aria-label={group}>
        {#if serverId !== undefined}
          <span class="server-heading" aria-hidden="true"><ServerBadge {serverId} /></span>
        {:else if group}
          <span class="caps-label" aria-hidden="true">{group}</span>
        {/if}
        <CheckboxList
          options={held}
          {selected}
          ontoggle={(value) => onchange(toggleSelectedValue(selected, value))}
        />
      </div>
    {/each}
  {/if}
</div>

<style>
  .checklist {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    min-width: 0;
  }

  .group {
    display: flex;
    flex-direction: column;
    gap: var(--space-1);
    min-width: 0;
  }

  .server-heading {
    display: flex;
  }
</style>
