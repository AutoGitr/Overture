---
sidebar_position: 8
title: Notifications
description: Hear when runs end, through Discord, Slack, Telegram, Gotify, ntfy or Apprise.
---

# Notifications

Set `NOTIFY_URL` and Overture posts to it when runs end, in the format the
address's service takes:

| Service       | `NOTIFY_URL`                                                                                                                                                                        |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Discord       | `https://discord.com/api/webhooks/…`                                                                                                                                                |
| Slack         | `https://hooks.slack.com/services/…`                                                                                                                                                |
| Telegram      | `https://api.telegram.org/bot<token>/sendMessage?chat_id=<chat>`                                                                                                                    |
| Gotify        | `https://<gotify>/message?token=<app token>`                                                                                                                                        |
| ntfy          | `https://ntfy.sh/<topic>`                                                                                                                                                           |
| Anything else | JSON with `title`, `body` and `type` (`success`, `warning`, `failure`), as [Apprise's API](https://github.com/caronc/apprise-api) takes it, reaching every service Apprise supports |

**Notifications** in the menu sets, per kind of run, whether failed or stopped
runs are announced, which completed runs are (never, always, with changes,
with errors), and whether only scheduled runs count. By default only failures
are announced. **Send test notification** checks the address.

Messages never carry secrets. A message that cannot be sent is logged, without
the URL, and never holds up the run.
