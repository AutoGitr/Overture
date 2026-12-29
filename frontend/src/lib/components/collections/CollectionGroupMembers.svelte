<script lang="ts">
  import type { CollectionRead } from "../../../generated/rest/types.gen";
  import { goToCollection } from "../../router/routes";
  import { countOf } from "../../utils/plural";
  import Checklist from "../ui/Checklist.svelte";
  import DetailForm from "../detail/DetailForm.svelte";

  let {
    members,
    set,
    candidates,
    busy,
    onadd,
  }: {
    members: readonly CollectionRead[];
    /** The group is a set, which creates its collections when it syncs. */
    set: boolean;
    /** Collections in other groups that can join this one. */
    candidates: readonly CollectionRead[];
    busy: boolean;
    /** Move the collections into the group; resolves the ids that failed to move. */
    onadd: (ids: number[]) => Promise<number[]>;
  } = $props();

  let filter = $state("");
  /** The ids of the ticked candidates. */
  let chosen = $state<string[]>([]);
  let shown = $derived.by(() => {
    const words = filter.trim().toLowerCase();
    return candidates.filter((row) => row.title.toLowerCase().includes(words));
  });
  async function add() {
    const failed = new Set((await onadd(chosen.map(Number))).map(String));
    chosen = chosen.filter((id) => failed.has(id));
  }
</script>

<DetailForm
  title="Members"
  {busy}
  description={members.length > 0
    ? `${countOf(members.length, "collection")} in the group.`
    : set
      ? "None yet: sync the group to create its collections."
      : "None yet: add collections below, or choose this group in a collection's Setup."}
>
  {#if members.length > 0}
    <ul class="members" aria-label="Collections in the group">
      {#each members as row (row.id)}
        <li>
          <button type="button" class="member" onclick={() => goToCollection(row)}>
            <span class="truncate">{row.title}</span>
            <span class="hint">{countOf(row.child_count, "title")}</span>
          </button>
        </li>
      {/each}
    </ul>
  {/if}
  {#if !set && candidates.length > 0}
    <div class="add">
      <input
        type="search"
        class="filter"
        placeholder="Filter collections"
        aria-label="Filter collections to add"
        bind:value={filter}
      />
      <!-- Under the group each is in now. Choosing all takes the shown ones beside
           those ticked before; clearing clears them all, shown or not. -->
      <Checklist
        label="Add collections"
        options={shown.map((row) => ({
          value: String(row.id),
          label: row.title,
          group: row.collection_group ?? undefined,
        }))}
        selected={chosen}
        onchange={(ids) => (chosen = ids)}
      />
      <div class="actions-row">
        <button
          type="button"
          class="btn btn-secondary"
          disabled={chosen.length === 0}
          onclick={add}
        >
          {chosen.length > 0 ? `Add ${countOf(chosen.length, "collection")}` : "Add collections"}
        </button>
      </div>
    </div>
  {/if}
</DetailForm>

<style>
  .members {
    display: grid;
    list-style: none;
  }

  .member {
    display: flex;
    justify-content: space-between;
    gap: var(--space-3);
    width: 100%;
    padding: var(--space-2);
    border-radius: var(--radius-sm);
    text-align: left;
  }

  @media (hover: hover) {
    .member:hover {
      background: var(--bg-hover);
    }
  }

  .add {
    display: flex;
    flex-direction: column;
    gap: var(--space-3);
  }

  .filter {
    max-width: 20rem;
  }
</style>
