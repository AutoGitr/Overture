import type { AuditResult } from "../../../generated/rest/types.gen";
import { collectionHref, itemHref } from "../../router/routes";
import { artSlot } from "../../utils/artTypes";

/** A link to the art or theme an audit row is about; null when what it names is gone. */
export function auditResultHref(result: AuditResult): string | null {
  const { item_id, collection_id, media_type, season_num, title, art_type } = result;
  const slot = art_type === "theme" ? art_type : artSlot(art_type, season_num);
  if (collection_id != null) return collectionHref({ id: collection_id, title }, slot);
  if (item_id == null || media_type == null) return null;
  return itemHref({ id: item_id, title, media_type }, slot);
}
