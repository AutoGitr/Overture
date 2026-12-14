import Img from "@theme-original/MDXComponents/Img";
import type { Props } from "@theme/MDXComponents/Img";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import styles from "./styles.module.css";

/** Screenshots are taken at twice the pixel density, so this is their real size. */
const realWidth = (props: Props): number => Number(props.width) / 2;

/**
 * The image fitted to the window, or, when it is taller than wide, at its real
 * size and scrolled. A click anywhere closes it, as Escape does.
 */
function Enlarged({ onClose, ...props }: Props & { onClose: () => void }): ReactNode {
  const { src, alt } = props;
  const tall = Number(props.height) > Number(props.width);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => dialog.current?.showModal(), []);

  // The page's paragraphs cannot hold a dialog, so it goes in the body.
  return createPortal(
    <dialog
      ref={dialog}
      className={styles.dialog}
      aria-label={alt}
      onClick={() => dialog.current?.close()}
      onClose={onClose}
    >
      <button type="button" className={styles.close} aria-label="Close">
        ×
      </button>
      <img
        src={src}
        alt={alt}
        className={tall ? undefined : styles.wide}
        style={tall ? { width: realWidth(props) } : undefined}
      />
    </dialog>,
    document.body,
  );
}

/** Screenshots, which name the color mode they are for, enlarge on click. */
export default function ImgWrapper(props: Props): ReactNode {
  const [enlarged, setEnlarged] = useState(false);
  if (!props.src?.endsWith("-mode-only")) return <Img {...props} />;

  return (
    <>
      <button
        type="button"
        className={styles.screenshot}
        style={{ maxWidth: realWidth(props) }}
        aria-haspopup="dialog"
        title="Enlarge"
        onClick={() => setEnlarged(true)}
      >
        <Img {...props} />
      </button>
      {enlarged && <Enlarged {...props} onClose={() => setEnlarged(false)} />}
    </>
  );
}
