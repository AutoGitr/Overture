import type {
  AssetRead,
  MediaItemRead,
  ThemeSearchResult,
} from "../../../generated/rest/types.gen";
import { YOUTUBE_ID_PATTERN } from "../../../generated/settings";

const YOUTUBE_ID = new RegExp(YOUTUBE_ID_PATTERN);

export function buildThemeSearchQuery(
  item: Pick<MediaItemRead, "title" | "year">,
  format: string,
): string {
  const template = format || "{title} theme";
  return template
    .replaceAll(/\{title\}/gi, () => item.title)
    .replaceAll(/\{year\}/gi, () => String(item.year ?? ""))
    .trim();
}

/** What a collection's theme is searched for; collections have no year. */
export function buildCollectionThemeSearchQuery(title: string): string {
  return `${title} main theme music ost`;
}

export function youtubeSearchUrl(query: string): string {
  return `https://www.youtube.com/results?search_query=${encodeURIComponent(query)}`;
}

export function formatThemeDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds < 0) return "";
  const wholeSeconds = Math.floor(seconds);
  const minutes = Math.floor(wholeSeconds / 60);
  const remainder = wholeSeconds % 60;
  return `${minutes}:${String(remainder).padStart(2, "0")}`;
}

export function youtubeEmbedUrl(videoId: string): string {
  return `https://www.youtube-nocookie.com/embed/${encodeURIComponent(videoId)}`;
}

export function isYouTubeUrl(value: string): boolean {
  return /(?:youtube\.com\/watch|youtu\.be\/|youtube\.com\/shorts\/)/.test(value);
}

/** The video ID a link names, when it is one the catalog contract accepts. */
export function extractYouTubeId(value: string): string | null {
  const candidate = /(?:v=|youtu\.be\/|shorts\/)([^&?#/\s]+)/.exec(value)?.[1];
  return candidate !== undefined && YOUTUBE_ID.test(candidate) ? candidate : null;
}

/** What names a theme as the subject's own: its current one, or a database's pick for it. */
export type ThemeSource = "current" | "overturedb" | "themerrdb";

/** The themes known of a title or collection, whatever is searched for. */
export type ThemeCandidates = {
  title: string;
  /** Its theme asset, when one is stored. */
  theme: Pick<AssetRead, "youtube_id" | "youtube_title" | "youtube_duration"> | null;
  overturedb: string | null;
  themerrdb: string | null;
};

export type ThemeResult = ThemeSearchResult & { sources: ThemeSource[] };

/** The candidates, each once: the current theme first, then each database's pick. */
export function candidateResults({
  title,
  theme,
  overturedb,
  themerrdb,
}: ThemeCandidates): ThemeResult[] {
  const results: ThemeResult[] = [];
  const add = (source: ThemeSource, id: string | null | undefined, stored: typeof theme) => {
    const listed = results.find((result) => result.id === id);
    if (listed) listed.sources.push(source);
    else if (id) {
      results.push({
        id,
        title: stored?.youtube_title ?? `${title} Theme`,
        channel: null,
        duration: stored?.youtube_duration ?? null,
        sources: [source],
      });
    }
  };
  add("current", theme?.youtube_id, theme);
  add("overturedb", overturedb, null);
  add("themerrdb", themerrdb, null);
  return results;
}

/** What is known of a video, with what YouTube *found* of it where it says something. */
function withFound(known: ThemeResult | undefined, found: ThemeSearchResult): ThemeResult {
  if (!known) return { ...found, sources: [] };
  return {
    ...known,
    title: found.title || known.title,
    channel: found.channel ?? known.channel,
    duration: found.duration ?? known.duration,
  };
}

/** The candidates and then the videos *found*, each once. */
export function themeResults(
  candidates: ThemeCandidates,
  found: ThemeSearchResult[],
): ThemeResult[] {
  const results = new Map(candidateResults(candidates).map((result) => [result.id, result]));
  for (const video of found) results.set(video.id, withFound(results.get(video.id), video));
  return [...results.values()];
}
