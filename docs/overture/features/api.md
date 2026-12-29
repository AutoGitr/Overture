---
sidebar_position: 9
title: REST API
description: The OpenAPI description, API keys and the health endpoints.
---

# REST API

The API is described in
[`openapi/overture.json`](https://github.com/AutoGitr/Overture/blob/main/openapi/overture.json)
and browsable at `/api/docs` once signed in.

## API keys

Create a key under **API keys** in the menu; it is shown once. Send it as the
`X-Api-Key` header. A key reads everything a signed-in user can and runs
collection previews, but changes nothing. Revoking it stops it at once.

The description names both ways to sign in, `Session` (the cookie) and
`ApiKey`, on every operation that needs one.

## Conventions

- Errors answer `{"detail": "..."}`; a 422 lists each schema issue and where
  it is, or says which rule the request breaks.
- 409 names what stands in the way, such as a missing setting or OvertureDB
  being off, or a name in use. 502 and 503 mean another service, such as a
  media server or TMDB, failed or cannot be reached; `detail` says which and
  why.
- Bodies over 1 MiB, 4 MiB for new collections or 20 MB for an image upload,
  get 413.
- Required JSON bodies reject `null`.
- A list's limit, such as 1,000 collections, counts repeats.

Errors in the web interface show a request ID that also appears in the log.

## Assets

Titles and collections carry `poster`, `background` and `theme` under
`assets`; a season carries `poster`. Each asset has:

| Field                                 | Meaning                                                                                                                                     |
| ------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `url`, `upload_hash` or `youtube_id`  | The selection, with its `source`; `selected` when there is one                                                                              |
| `content_hash`                        | The bytes Overture holds for the selection                                                                                                  |
| `status`                              | `complete` when every place holds those bytes, `partial` when some do, else `missing`; unneeded assets are complete                         |
| `deliveries`                          | One per place; `server_id` is `null` for the title's folder, `delivered` means it holds Overture's bytes, `present` that something is there |
| `file`, `width`, `height`, `duration` | The file in the folder and its size or length                                                                                               |

## Useful endpoints

| Endpoint                                                     | Returns                                              |
| ------------------------------------------------------------ | ---------------------------------------------------- |
| `GET /api/health`                                            | Liveness                                             |
| `GET /api/ready`                                             | 503 naming the failed checks until Overture is ready |
| `GET /api/media-server/links`                                | Where each server's web app opens items              |
| `GET /api/library/items/{id}/record`                         | A title's stored rows and derived values             |
| `GET /api/collections/{id}/record`                           | A collection's stored rows and derived values        |
| `GET /api/collections/{id}/art/{art_type}/generated/{style}` | Art generated from the collection's title            |

## Live updates

The web interface follows changes over a WebSocket at `/ws`; a reverse proxy
must pass the upgrade (see [Reverse proxy](../install/reverse-proxy.md)).
