<script lang="ts">
  import FileUp from "@lucide/svelte/icons/file-up";
  import type { PresetItem, PresetListing } from "../../../generated/rest/types.gen";
  import type {
    CollectionDraft,
    PresetChoice,
  } from "../../features/collections/collectionDraft.svelte";
  import { errorMessage } from "../../utils/errors";
  import type { SelectOption } from "../../utils/selectOptions";
  import FieldRow from "../ui/FieldRow.svelte";
  import Select from "../ui/Select.svelte";

  let { draft }: { draft: CollectionDraft } = $props();

  const id = $props.id();

  /** The heading a listing's items sit under: its category, or the file it came from. */
  function heading(listing: PresetListing) {
    if (listing === draft.file) return "From file";
    const category = listing.preset?.category ?? "other";
    return category.charAt(0).toUpperCase() + category.slice(1);
  }

  function keyOf(listing: PresetListing, item: PresetItem) {
    return `${listing.id}/${item.kind}/${item.name}`;
  }

  /** The gallery comes ordered by category and title, a file read from disk first. */
  let listings = $derived([
    ...(draft.file ? [draft.file] : []),
    ...(draft.presets.data?.presets ?? []),
  ]);
  let choices = $derived(
    new Map(
      listings.flatMap((listing) =>
        listing.items.flatMap((item): [string, PresetChoice][] => {
          const { name, addition } = item;
          const key = keyOf(listing, item);
          return addition ? [[key, { key, listing, name, addition }]] : [];
        }),
      ),
    ),
  );
  let options = $derived<SelectOption[]>(
    listings.flatMap((listing) =>
      listing.items.map((item) => ({
        value: keyOf(listing, item),
        label: item.name,
        disabled: !item.addition,
        detail: item.addition
          ? // A preset of several says which each belongs to.
            listing.items.length > 1
            ? listing.preset?.title
            : undefined
          : "No library for it",
        group: heading(listing),
      })),
    ),
  );
  let chosen = $derived.by(() => {
    const key = draft.preset?.key;
    return key !== undefined && choices.has(key) ? key : null;
  });
  /**
   * One preset chosen fills the form; several are each saved as they are.
   * Choosing one again, after several, fills the form with it.
   */
  let picked = $derived<string[]>(chosen === null ? [] : [chosen]);
  let several = $derived(picked.length > 1);
  function pick(keys: string[]) {
    picked = keys;
    const [only] = keys;
    const choice = keys.length === 1 && only !== undefined ? choices.get(only) : undefined;
    if (choice) draft.applyPreset(choice);
  }
  async function addPicked() {
    await draft.addPresets(picked.flatMap((key) => choices.get(key) ?? []));
  }
  /** The group the collection's preset came with, whose defaults saving gives. */
  let presetGroup = $derived(
    draft.preset?.addition.kind === "collection" ? draft.preset.addition.source_group : null,
  );
  let galleryError = $derived(
    draft.presets.error
      ? errorMessage(draft.presets.error, "Could not load OvertureDB's presets")
      : draft.presets.data?.error,
  );
</script>

<!-- Its notes stay inside the field, so choosing a preset never moves the
     fields beside it to another row. -->
<FieldRow
  label="Presets"
  for="{id}-preset"
  hint={several
    ? "Each is saved as choosing it alone and saving would: in every library of its kind, with your defaults."
    : draft.preset?.listing.preset
      ? `${draft.preset.listing.preset.title}: ${draft.preset.listing.preset.description}`
      : "Fills the form from an OvertureDB preset or an exported file; change anything before saving."}
>
  <div class="preset-choice">
    <div class="preset-select">
      <Select
        id="{id}-preset"
        {options}
        placeholder={draft.presets.isFetching ? "Loading presets..." : "Start from presets"}
        bind:values={() => picked, pick}
      />
    </div>
    {#if several}
      <button
        type="button"
        class="btn btn-primary btn-sm"
        disabled={draft.busy}
        onclick={() => void addPicked()}>Add {picked.length}</button
      >
    {/if}
    <label class="btn btn-secondary btn-sm load-file"
      ><FileUp size={14} />Load file
      <input
        class="sr-only"
        type="file"
        accept="application/json,.json"
        disabled={draft.fileRequest.isPending}
        onchange={(event) => {
          const file = event.currentTarget.files?.[0];
          if (file) void draft.loadFile(file);
          event.currentTarget.value = "";
        }}
      /></label
    >
    {#if galleryError}<p class="hint" role="status">{galleryError}</p>{/if}
    {#if !several}
      {#each draft.preset?.listing.setup ?? [] as setup (setup)}
        <p class="hint" role="status">{setup}</p>
      {/each}
      {#if presetGroup}
        <p class="hint">
          Saving gives the group "{presetGroup.name}" the preset's defaults wherever it leaves one
          at Default.
        </p>
      {/if}
    {/if}
  </div>
</FieldRow>

<style>
  .preset-choice {
    display: flex;
    flex-wrap: wrap;
    gap: var(--space-2);
    align-items: center;
  }

  .preset-select {
    flex: 1 1 14rem;
    min-width: 0;
  }

  /* The input is hidden, so its label shows where focus is. */
  .load-file:focus-within {
    box-shadow: var(--focus-ring);
  }

  .hint {
    flex-basis: 100%;
  }
</style>
