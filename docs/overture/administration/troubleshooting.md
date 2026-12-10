---
sidebar_position: 5
title: Troubleshooting
description: The first thing to check for each common problem.
---

# Troubleshooting

| Problem                              | Check                                                                                              |
| ------------------------------------ | -------------------------------------------------------------------------------------------------- |
| Overture exits at start              | The log, required settings, and permissions                                                        |
| `/api/ready` returns 503             | The failed checks it names, then the log                                                           |
| Sign-in loops or live updates fail   | `APP_URL`, proxy WebSocket setup, `TRUSTED_PROXY_CIDRS`                                            |
| Library is empty                     | Run Sync; check the media server connection, selected libraries and matching media paths           |
| Saving files fails                   | The container or `overture` user can write and rename in each media folder                         |
| The server shows old artwork         | Run Audit; check the [media server settings](../install/server-settings.mdx)                       |
| The server makes its own collections | Turn off automatic collections; see [media server settings](../install/server-settings.mdx)        |
| Themes are saved but never play      | Turn on theme music in each app; see [media server settings](../install/server-settings.mdx)       |
| Plex cannot be reached               | DNS rebinding protection blocking `plex.direct`; see [Media servers](../install/media-servers.mdx) |
| Themes fail to download              | `THEME_DOWNLOAD_WORKERS`, since YouTube blocks addresses that download too fast                    |
| YouTube asks to sign in              | `YOUTUBE_COOKIES_FILE`; see [Sign in to YouTube](../features/themes.md#sign-in-to-youtube)         |

Still stuck? Open an [issue](https://github.com/AutoGitr/Overture/issues/new/choose)
with the redacted log lines around the problem, your version and how Overture
is installed. See [Support](../support.md).
