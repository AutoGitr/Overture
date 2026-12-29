import { MATCH_THRESHOLD_DEFAULT, MATCH_THRESHOLD_MAX } from "../../../generated/settings";
import { amount, readJson, writeJson } from "../storage";

const THRESHOLD_KEY = "artPanel_threshold";

/** The match threshold used last, the same for every slot. */
export function readMatchThreshold(): number {
  return readJson(THRESHOLD_KEY, amount(MATCH_THRESHOLD_DEFAULT));
}

/** Remember *value* as the match threshold, kept a whole distance the backend takes. */
export function saveMatchThreshold(value: number | null): number {
  const threshold = Math.round(
    Math.min(Math.max(value ?? MATCH_THRESHOLD_DEFAULT, 0), MATCH_THRESHOLD_MAX),
  );
  writeJson(THRESHOLD_KEY, threshold);
  return threshold;
}

/** How close a pHash distance is, the same for a candidate and for a match threshold. */
export function distanceBand(distance: number): {
  tone: "success" | "warning" | "danger";
  label: string;
} {
  if (distance <= 3) return { tone: "success", label: "strict" };
  if (distance <= 7) return { tone: "warning", label: "normal" };
  return { tone: "danger", label: "loose" };
}
