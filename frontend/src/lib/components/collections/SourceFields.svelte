<script lang="ts">
  import type { InPlace } from "../../utils/draft.svelte";
  import { alphabetical } from "../../utils/sidebar/alphabetical";
  import { createQuery } from "@tanstack/svelte-query";
  import {
    getCollectionCapabilitiesOptions,
    listRadarrTagsOptions,
    listSonarrTagsOptions,
  } from "../../../generated/rest/@tanstack/svelte-query.gen";
  import type {
    ArrTagRead,
    CollectionSourceOutput,
    MediaType,
    TmdbPersonRole,
  } from "../../../generated/rest/types.gen";
  import { CHART_LABELS } from "../../../generated/settings";
  import { splitList } from "../../utils/collections/collectionCriteria";
  import { settingsState } from "../../stores/settingsState.svelte";
  import CheckboxList from "../ui/CheckboxList.svelte";
  import IdListInput from "../ui/IdListInput.svelte";
  import { toggleSelectedValue } from "../../utils/popupSelection";
  import Select from "../ui/Select.svelte";
  import SourcePicker from "./SourcePicker.svelte";

  let {
    source: edited,
    mediaType,
    label,
  }: {
    source: InPlace<CollectionSourceOutput>;
    mediaType: MediaType;
    /** Names the condition the inputs belong to, for assistive technology. */
    label: string;
  } = $props();
  let source = $derived(edited.current);

  const capabilities = createQuery(() => ({
    ...getCollectionCapabilitiesOptions({ query: { media_type: mediaType } }),
    enabled: source.type === "tmdb_chart",
  }));
  let charts = $derived(
    alphabetical(capabilities.data?.charts ?? [], (chart) => CHART_LABELS[chart]).map((chart) => ({
      value: chart,
      label: CHART_LABELS[chart],
    })),
  );

  const radarrTags = createQuery(() => ({
    ...listRadarrTagsOptions(),
    enabled: source.type === "radarr_tag",
  }));
  const sonarrTags = createQuery(() => ({
    ...listSonarrTagsOptions(),
    enabled: source.type === "sonarr_tag",
  }));
  /** The tags Radarr or Sonarr has, for a source that names its tags. */
  let tags = $derived((source.type === "radarr_tag" ? radarrTags : sonarrTags).data);
  /** Every tag in *known*, and those *named* by the condition even if the app lacks them. */
  function tagLabels(known: ArrTagRead[], named: string[]) {
    const labels = new Set([...known.map((tag) => tag.label), ...named]);
    return alphabetical([...labels], (tag) => tag);
  }

  const ROLES: readonly (readonly [TmdbPersonRole, string])[] = [
    ["actor", "Actor"],
    ["director", "Director"],
    ["producer", "Producer"],
    ["writer", "Writer"],
  ];
</script>

<div class="source-fields">
  {#if source.type === "tmdb_collection"}
    <SourcePicker
      kind="franchise"
      {label}
      id={source.collection_id}
      onpick={(id) => {
        source.collection_id = id;
      }}
    />
  {:else if source.type === "tmdb_list"}
    <IdListInput
      label="{label} TMDB list IDs"
      placeholder="TMDB list IDs or links, e.g. 123, 456"
      ids={source.list_ids}
      onchange={(ids) => {
        source.list_ids = ids;
      }}
    />
  {:else if source.type === "tmdb_item"}
    <IdListInput
      label="{label} TMDB IDs"
      placeholder="TMDB {mediaType === 'movie' ? 'movie' : 'show'} IDs or links, e.g. 550, 680"
      ids={source.tmdb_ids}
      onchange={(ids) => {
        source.tmdb_ids = ids;
      }}
    />
    {#if settingsState.current.tmdb_configured}
      <SourcePicker
        kind="title"
        {label}
        {mediaType}
        onpick={(id) => {
          if (!source.tmdb_ids.includes(id)) {
            source.tmdb_ids = [...source.tmdb_ids, id];
          }
        }}
      />
    {/if}
  {:else if source.type === "tmdb_person"}
    <SourcePicker
      kind="person"
      {label}
      id={source.person_id}
      onpick={(id, name) => {
        source.person_id = id;
        // A typed ID names no one, so a name from an earlier pick would mislead.
        source.person_name = name;
      }}
    />
    <input
      aria-label="{label} person name"
      placeholder="Name (optional)"
      value={source.person_name ?? ""}
      oninput={(event) => {
        source.person_name = event.currentTarget.value || null;
      }}
    />
    <div role="group" aria-label="{label} credits">
      <!-- A person source needs at least one role, so its last one cannot be cleared. -->
      <CheckboxList
        options={ROLES.map(([value, roleLabel]) => {
          const last = source.roles.length === 1 && source.roles[0] === value;
          return {
            value,
            label: roleLabel,
            disabled: last,
            title: last ? "A person source needs at least one credit" : undefined,
          };
        })}
        selected={source.roles}
        ontoggle={(role) => {
          source.roles = toggleSelectedValue(source.roles, role);
        }}
      />
    </div>
  {:else if source.type === "tmdb_chart"}
    <Select label="{label} TMDB chart" options={charts} bind:value={source.chart} />
    <input
      type="number"
      required
      min="1"
      max="500"
      aria-label="{label} chart length"
      title="How many of the chart's top titles count"
      value={source.limit}
      oninput={(event) => {
        if (event.currentTarget.value) {
          source.limit = event.currentTarget.valueAsNumber;
        }
      }}
    />
  {:else if source.type === "mdblist"}
    <input
      required
      aria-label="{label} MDBList lists"
      placeholder="MDBList list URLs or IDs, or user/list, separated by commas"
      value={source.identifiers.join(", ")}
      onchange={(event) => {
        source.identifiers = splitList(event.currentTarget.value);
      }}
    />
    <SourcePicker
      kind="mdblist"
      {label}
      onpick={(id) => {
        if (!source.identifiers.includes(String(id))) {
          source.identifiers = [...source.identifiers, String(id)];
        }
      }}
    />
  {:else}
    {const selected = $derived(source.tags)}
    {#if tags?.length}
      <div role="group" aria-label="{label} tags">
        {#each tagLabels(tags, selected) as tag (tag)}
          <button
            type="button"
            class={["btn btn-sm", selected.includes(tag) ? "btn-secondary" : "btn-ghost"]}
            aria-pressed={selected.includes(tag)}
            onclick={() => {
              source.tags = toggleSelectedValue(source.tags, tag);
            }}>{tag}</button
          >
        {/each}
      </div>
    {:else}
      <input
        required
        aria-label="{label} tags"
        placeholder="Tag names, separated by commas"
        value={selected.join(", ")}
        onchange={(event) => {
          source.tags = splitList(event.currentTarget.value);
        }}
      />
    {/if}
  {/if}
</div>

<style>
  .source-fields {
    display: flex;
    flex-direction: column;
    gap: var(--space-2);
    min-width: 0;
  }
</style>
