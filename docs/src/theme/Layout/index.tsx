import Head from "@docusaurus/Head";
import type { WrapperProps } from "@docusaurus/types";
import useBaseUrl from "@docusaurus/useBaseUrl";
import Layout from "@theme-original/Layout";
import type LayoutType from "@theme/Layout";
import type { ReactNode } from "react";
import { useBrand } from "../../brand";

/** Every page, with the tab icon and link preview of the project it documents. */
export default function LayoutWrapper(props: WrapperProps<typeof LayoutType>): ReactNode {
  const brand = useBrand();
  const icon = useBaseUrl(`${brand}-tab.svg`);
  const preview = useBaseUrl(`${brand}-social.png`, { absolute: true });
  return (
    <>
      <Layout {...props} />
      {/* After the layout, so it replaces the site-wide preview image. */}
      <Head>
        <link rel="icon" href={icon} />
        <meta property="og:image" content={preview} />
        <meta name="twitter:image" content={preview} />
      </Head>
    </>
  );
}
