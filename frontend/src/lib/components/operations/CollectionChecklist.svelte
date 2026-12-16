<script lang="ts">
  import {
    chooseEveryCollection,
    toggleCollection,
    toggleCollectionGroup,
    type ChoosableCollection,
    type CollectionChoice,
  } from "../../utils/popupSelection";
  import Checklist from "../ui/Checklist.svelte";
  import CheckboxList from "../ui/CheckboxList.svelte";

  let {
    groups,
    collections,
    choice = chooseEveryCollection(false),
    onchange,
  }: {
    /** The groups a run can choose. */
    groups: string[];
    /** The collections a run can also choose one by one. */
    collections: ChoosableCollection[];
    /** What is chosen; left out while another choice, such as the sidebar's, applies. */
    choice?: CollectionChoice;
    onchange: (choice: CollectionChoice) => void;
  } = $props();

  let chosenGroups = $derived<ReadonlySet<string>>(new Set(choice.all ? groups : choice.groups));
  let chosenIds = $derived<ReadonlySet<number>>(new Set(choice.ids));
  let filter = $state("");
  /** Collections a chosen group already covers show as chosen, and stay so. */
  let options = $derived(
    collections
      .filter((row) => row.title.toLowerCase().includes(filter.trim().toLowerCase()))
      .map((row) => {
        const covered = chosenGroups.has(row.group);
        return {
          value: String(row.id),
          label: row.title,
          disabled: covered,
          title: covered ? `Chosen with ${row.group}` : undefined,
        };
      }),
  );
  let selected = $derived(
    collections
      .filter((row) => chosenGroups.has(row.group) || chosenIds.has(row.id))
      .map((row) => String(row.id)),
  );
</script>

<div class="collection-checklist">
  <Checklist
    label="Collections"
    groups={[
      {
        key: "groups",
        label: "Groups",
        options: groups.map((group) => ({
          id: group,
          label: group,
          checked: chosenGroups.has(group),
        })),
      },
    ]}
    allSelected={choice.all}
    someSelected={selected.length > 0 || chosenGroups.size > 0}
    ontoggle={(_key, group) => onchange(toggleCollectionGroup(choice, group, groups, collections))}
    ontoggleall={(checked) => onchange(chooseEveryCollection(checked))}
  />
  {#if collections.length > 0}
    <details>
      <summary class="caps-label">
        Specific collections{choice.ids.length > 0 ? ` (${choice.ids.length})` : ""}
      </summary>
      <div class="specific">
        <input
          type="search"
          class="filter"
          placeholder="Filter collections"
          aria-label="Filter collections"
          bind:value={filter}
        />
        <CheckboxList
          {options}
          {selected}
          ontoggle={(value) => onchange(toggleCollection(choice, Number(value)))}
        />
      </div>
    </details>
  {/if}
</div>

<style>
  .collection-checklist {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
  }

  summary {
    cursor: pointer;
  }

  .specific {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    margin-top: var(--space-2);
  }

  .filter {
    max-width: 20rem;
  }
</style>
