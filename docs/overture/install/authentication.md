---
sidebar_position: 7
title: Authentication
description: Password sign-in, single sign-on with OpenID Connect, or open access.
---

# Authentication

Choose sign-in with `AUTH_MODE`:

| Mode                 | Sign-in            | Required settings                                                    |
| -------------------- | ------------------ | -------------------------------------------------------------------- |
| `password` (default) | Password           | `APP_PASSWORD_HASH`                                                  |
| `oidc`               | OpenID Connect SSO | `APP_URL`, `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` |
| `both`               | Password or SSO    | Both sets above                                                      |
| `none`               | Open access        |                                                                      |

:::warning

`AUTH_MODE=none` lets anyone who reaches the port in. Use it only on a
trusted network or behind a proxy that handles sign-in, never on the internet.
Overture still refuses changes sent from another site's page.

:::

## Password

`overture password hash` asks for a password twice and prints a line such as
`APP_PASSWORD_HASH='$argon2id$...'`. Paste the whole line, quotes included,
into `.env` or `overture.env`. In a form such as Unraid's container settings,
paste only the hash, starting with `$argon2id$`, without the quotes. Use 15
characters or more. Other Argon2id
hashes work too.

```sh
docker run --rm -it ghcr.io/autogitr/overture password hash # Docker
```

```sh
overture password hash # Linux service
```

Add `--password-stdin` (and `-i` instead of `-it` for Docker) to read the
password from a pipe. Restart Overture to apply it
(`docker compose up -d --force-recreate` or `sudo systemctl restart overture`);
this signs out every password session.

## SSO with OpenID Connect

Every signed-in user has full access, so limit who may sign in at your
identity provider.

1. Register a confidential web client using the authorization code flow with
   PKCE and `client_secret_basic`, scopes `openid profile email`, and these
   URIs:
   - Redirect: `https://overture.example.com/api/auth/oidc/callback`
   - Post-logout redirect: `https://overture.example.com/login?autologin=0`
2. Set `APP_URL`, `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`,
   and optionally `OIDC_DISPLAY_NAME` and `OIDC_AUTO_LOGIN`.

OIDC needs HTTPS, except on loopback, so it usually sits behind a
[reverse proxy](reverse-proxy.md). With Authentik, the issuer includes its path
and trailing slash, such as `https://auth.example.com/application/o/overture/`.

## API keys

Scripts and dashboards use read-only API keys; see
[REST API](../features/api.md).
