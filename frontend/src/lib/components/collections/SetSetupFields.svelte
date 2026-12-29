<script lang="ts">
  import { DIMENSION_LABELS, TEXT_LIMITS } from "../../../generated/settings";
  import type { CollectionDimensionRead, SetDimension } from "../../../generated/rest/types.gen";
  import FieldRow from "../ui/FieldRow.svelte";
  import Select from "../ui/Select.svelte";

  let {
    dimension,
    titleFormat = $bindable(),
    dimensions,
    onchoose,
  }: {
    dimension: SetDimension;
    titleFormat: string;
    dimensions: CollectionDimensionRead[];
    onchoose: (dimension: CollectionDimensionRead) => void;
  } = $props();

  const id = $props.id();
</script>

<!-- What a set splits by, and how it titles each collection. -->
<FieldRow label="Split by" for="{id}-dimension">
  <Select
    id="{id}-dimension"
    options={dimensions.map((entry) => ({
      value: entry.dimension,
      label: entry.label,
      choose: () => onchoose(entry),
    }))}
    placeholder="{DIMENSION_LABELS[dimension]} (not offered for these libraries)"
    value={dimension}
  />
</FieldRow>
<FieldRow
  label="Title template"
  for="{id}-title"
  hint={"{value} becomes each value, such as 1990 or Action."}
>
  <input
    id="{id}-title"
    required
    maxlength={TEXT_LIMITS.setTitleFormat}
    bind:value={titleFormat}
    placeholder={"{value}"}
  />
</FieldRow>
