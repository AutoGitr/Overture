import { client } from "../../generated/rest/client.gen";
import type {
  OidcLoginData,
  ProxyCollectionImageData,
  ProxyItemProviderArtData,
  ServeCollectionLocalImageData,
  ServeLocalImageData,
} from "../../generated/rest/types.gen";

/** The endpoints the browser loads itself, as an image source or a redirect. */
type Loaded =
  | OidcLoginData
  | ProxyCollectionImageData
  | ProxyItemProviderArtData
  | ServeCollectionLocalImageData
  | ServeLocalImageData;

/** The address of an endpoint the browser loads itself, a same-origin path like every request's. */
export function apiUrl(endpoint: Loaded): string {
  return client.buildUrl<Loaded>({ ...endpoint, baseUrl: "" });
}

/** Where the OIDC sign-in starts, returning to *returnTo* once signed in. */
export function oidcLoginUrl(returnTo: string): string {
  return apiUrl({ url: "/api/auth/oidc/login", query: { return_to: returnTo } });
}
