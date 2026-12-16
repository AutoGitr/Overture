import { countOf } from "../plural";
import type { ArtMatchResponse } from "../../../generated/rest/types.gen";
import { MATCH_THRESHOLD_DEFAULT, MATCH_THRESHOLD_MAX } from "../../../generated/settings";

/**
 * The words a match outcome is reported in.
 *
 * An Assets run writes these reasons into its job log from
 * `src/overture/services/asset_runs/sources.py`; a single-slot match builds its own line from
 * the REST response. Both read "<Outcome> - <reason>", so the same situation
 * is described the same way wherever the user meets it.
 */
const REJECTED_CANDIDATES = "rejected on size or aspect ratio";

/** What the candidates were compared against, as said in a status line. */
const REFERENCE_LABELS: Record<NonNullable<ArtMatchResponse["reference"]>, string> = {
  local_file: "the local file",
  media_server: "the media server's image",
  saved_url: "the saved URL's image",
};

/** A stored threshold as a whole pHash distance from 0 to the backend's maximum. */
export function clampMatchThreshold(value: unknown): number {
  if (value == null || value === "") return MATCH_THRESHOLD_DEFAULT;
  const parsed = Number(value);
  return Number.isNaN(parsed)
    ? MATCH_THRESHOLD_DEFAULT
    : Math.max(0, Math.min(MATCH_THRESHOLD_MAX, Math.round(parsed)));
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

export type MatchStatus = {
  /** The line to show. */
  text: string;
  /** Whether the slot needs nothing further: at least one candidate matched. */
  settled: boolean;
};

function comparisonErrors(result: ArtMatchResponse): string[] {
  const errors = [...result.errors];
  if (result.failed) errors.push(`could not compare ${result.failed} artwork candidates`);
  return errors;
}

function matchedStatusLine(
  result: ArtMatchResponse,
  against: string,
  rejectedNote: string,
  errors: string[],
): MatchStatus {
  const { matches } = result;
  const perfect = matches.filter((match) => match.perfect_match).length;
  const reference = REFERENCE_LABELS[result.reference ?? "local_file"];
  const perfectNote = perfect ? `, ${perfect} identical to ${reference}` : "";
  const errorNote = errors.length > 0 ? `; incomplete comparison: ${errors.join("; ")}` : "";
  return {
    text: `Matched ${matches.length} of ${result.total_compared} compared${against}${perfectNote}${rejectedNote}${errorNote}`,
    settled: true,
  };
}

function unmatchedReason(
  result: ArtMatchResponse,
  threshold: number,
  against: string,
  rejected: number,
  rejectedNote: string,
): string {
  if (result.reason) return result.reason;
  if (!result.total_compared) {
    return rejected
      ? `${countOf(rejected, "candidate")} ${REJECTED_CANDIDATES}`
      : "no candidates returned by enabled artwork providers";
  }
  return `nothing within distance ${threshold}${against}${rejectedNote}`;
}

/** Describe what a single-slot match found, and why. */
export function matchStatusLine(result: ArtMatchResponse, threshold: number): MatchStatus {
  const rejected = result.prefiltered;
  const rejectedNote = rejected > 0 ? `, ${rejected} ${REJECTED_CANDIDATES}` : "";
  const against = result.reference ? ` against ${REFERENCE_LABELS[result.reference]}` : "";
  const errors = comparisonErrors(result);

  if (result.matches.length > 0) {
    return matchedStatusLine(result, against, rejectedNote, errors);
  }
  if (errors.length > 0) {
    return { text: `Error - ${errors.join("; ")}`, settled: false };
  }
  return {
    text: `No match - ${unmatchedReason(result, threshold, against, rejected, rejectedNote)}`,
    settled: false,
  };
}
