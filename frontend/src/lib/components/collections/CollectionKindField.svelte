<script lang="ts">
  import FieldRow from "../ui/FieldRow.svelte";
  import SegmentedControl from "../ui/SegmentedControl.svelte";

  let {
    smart = $bindable(),
    mixedServers,
    setDecides = false,
  }: {
    smart: boolean;
    /** Some libraries are on Jellyfin or Emby, which keep the collection regular. */
    mixedServers: boolean;
    /** The collection is one that a set makes, which decides the type instead of this control. */
    setDecides?: boolean;
  } = $props();

  const KINDS = [
    ["regular", "Regular"],
    ["smart", "Smart"],
  ] as const;

  let hint = $derived(
    [
      setDecides && "Its group's set decides whether its collections are smart.",
      smart
        ? "Plex evaluates it live, per user, with every Plex filter. Conditions Plex has no filter for, such as lists, tags and TMDB facts, label the items they match so Plex can filter on the labels; Overture refreshes those labels on each sync."
        : "Overture evaluates it on each sync from the library metadata, TMDB facts and lists it stored, so play state is as of the last library sync.",
      smart && mixedServers
        ? "Jellyfin and Emby have no smart collections, so in their libraries it stays regular."
        : null,
    ]
      .filter(Boolean)
      .join(" "),
  );
</script>

<!-- Whether Plex or Overture evaluates a collection, or each collection of a set. -->
<FieldRow label="Collection type" {hint}>
  <SegmentedControl
    label="Collection type"
    options={KINDS}
    disabled={setDecides}
    bind:value={() => (smart ? "smart" : "regular"), (kind) => (smart = kind === "smart")}
  />
</FieldRow>
