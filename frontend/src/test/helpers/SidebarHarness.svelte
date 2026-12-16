<script lang="ts">
  import { toLibrarySummary } from "../../lib/rest/mediaItemSummary";
  import { QueryClientProvider, type QueryClient } from "@tanstack/svelte-query";
  import type { MediaItemRead, MediaItemSummary } from "../../generated/rest/types.gen";
  import Sidebar from "../../lib/components/sidebar/Sidebar.svelte";

  let {
    client,
    loading = false,
    movies = [],
    totalMovies = 0,
    totalShows = 0,
    shows = [],
  }: {
    client: QueryClient;
    loading?: boolean;
    movies?: (MediaItemSummary | MediaItemRead)[];
    totalMovies?: number;
    totalShows?: number;
    shows?: (MediaItemSummary | MediaItemRead)[];
  } = $props();

  const normalize = (items: (MediaItemSummary | MediaItemRead)[]): MediaItemSummary[] =>
    items.map((item) => ("copies" in item ? toLibrarySummary(item) : item));
</script>

<QueryClientProvider {client}>
  <Sidebar
    {loading}
    movies={normalize(movies)}
    {totalMovies}
    {totalShows}
    shows={normalize(shows)}
  />
</QueryClientProvider>
