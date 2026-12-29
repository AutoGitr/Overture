import { getCatalogStatusOptions } from "../../generated/rest/@tanstack/svelte-query.gen";
import type { CatalogStatus } from "../../generated/rest/types.gen";
import { queryClient } from "../../lib/rest/queryClient";

/** Answer the catalog's status with *status*, without a request. */
export function storeCatalogStatus(status: CatalogStatus): void {
  queryClient.setQueryData(getCatalogStatusOptions().queryKey, status);
}
