import type { ServerType } from "../../generated/rest/types.gen";

/** What a colour can say, each drawn by the `data-tone` styles in app.css. */
export type Tone =
  | "accent"
  | "success"
  | "warning"
  | "danger"
  | "info"
  | "violet"
  | "muted"
  | "downloading"
  | "art"
  | "theme"
  | ServerType;
