<script module lang="ts">
  import { TEXT_LIMITS } from "../../../generated/settings";
</script>

<script lang="ts">
  import type { CollectionDefaults } from "../../../generated/rest/types.gen";
  import type { InPlace } from "../../utils/draft.svelte";
  import FieldRow from "../ui/FieldRow.svelte";
  import InheritedSelect from "./InheritedSelect.svelte";
  import { REMOVE_KEEP, type PolicyLevel } from "./CollectionPolicyFields.svelte";

  let {
    policy: edited,
    level,
    defaults,
  }: {
    policy: InPlace<Partial<CollectionDefaults>>;
    level: PolicyLevel;
    defaults?: Partial<CollectionDefaults>;
  } = $props();
  let policy = $derived(edited.current);

  const id = $props.id();
  let inherits = $derived(level !== "global");
</script>

{#if level !== "global"}
  <FieldRow
    label="Active from (MM-DD)"
    for="{id}-from"
    hint={level === "collection"
      ? "Blank takes the group's dates, all year without them. A range can cross New Year."
      : "Blank for all year. A range can cross New Year."}
  >
    <input
      id="{id}-from"
      maxlength={TEXT_LIMITS.seasonalDate}
      size="8"
      placeholder={defaults?.active_start_mmdd ?? "All year"}
      value={policy.active_start_mmdd ?? ""}
      oninput={(event) => (policy.active_start_mmdd = event.currentTarget.value.trim() || null)}
    />
  </FieldRow>
  <FieldRow label="Active until (MM-DD)" for="{id}-until">
    <input
      id="{id}-until"
      maxlength={TEXT_LIMITS.seasonalDate}
      size="8"
      placeholder={defaults?.active_end_mmdd ?? "All year"}
      value={policy.active_end_mmdd ?? ""}
      oninput={(event) => (policy.active_end_mmdd = event.currentTarget.value.trim() || null)}
    />
  </FieldRow>
{/if}
<InheritedSelect
  label="When inactive"
  {inherits}
  bind:value={policy.delete_when_inactive}
  inherited={defaults?.delete_when_inactive}
  options={REMOVE_KEEP}
/>
